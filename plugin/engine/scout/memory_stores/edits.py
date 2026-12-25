"""An agent's change to one of Scout's own copies, as a proposal.

A sync puts the copy back whatever happens. When the vault's note is still the one Scout copied, what the agent changed
is offered to the owner first (``scoutctl inbox review``). It is a ``note_edit``, exact replacements in that note, when
accepting it could work: plain text only and the note's structure unchanged
(:func:`scout.delegate_review.apply_note_edits`), and no other agent or person reads the note
(:func:`scout.delegate_review.edit_audience`). Else it is an ``observation`` holding the lines the agent wrote. Text
that breaks the rules of both is only kept (:data:`scout.memory_stores.sync.EDITS_DIR`), as is a change to a note that
has moved on since: compared with the new note, it would undo the owner's own edit.
"""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
from pathlib import Path

from scout import delegate_proposals as dp
from scout.memory_stores.record import MemoryRecord
from scout.memory_stores.store import Binding
from scout.repo_sync import RepoSyncError

MAX_GROWTH = 64 * 1024  # bytes an agent's version may add and still be compared; a proposal holds far less
MAX_LINES = 2000  # changed lines compared, on each side: the time a comparison takes grows faster than they do
# Changed copies compared, as many as one import proposes: an agent that rewrote every copy doesn't fill the review.
MAX_PER_SYNC = 50


def _body(text: str) -> str:
    from scout.kb.frontmatter import frontmatter_block

    lines = text.split("\n")
    block = frontmatter_block(lines)
    return text if block is None else "\n".join(lines[len(block) + 2 :])


def _changes(before: str, after: str) -> list[tuple[int, int, str]] | None:
    """``(start, end, new)`` in ``before`` for each run of changed lines; None when there are too many to compare."""
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    short = min(len(a), len(b))
    head = next((n for n in range(short) if a[n] != b[n]), short)
    tail = next((n for n in range(short - head) if a[-1 - n] != b[-1 - n]), short - head)
    was, now = a[head : len(a) - tail], b[head : len(b) - tail]
    if max(len(was), len(now)) > MAX_LINES:
        return None
    at = [sum(map(len, a[:head]))]
    for line in was:
        at.append(at[-1] + len(line))
    matcher = difflib.SequenceMatcher(None, was, now)  # autojunk stays on: many equal lines would take minutes
    return [(at[i], at[j], "".join(now[k:m])) for tag, i, j, k, m in matcher.get_opcodes() if tag != "equal"]


def _narrowed(text: str, start: int, end: int, new: str) -> tuple[int, int, str]:
    """The same change without the words both sides begin and end with, so a link beside it isn't part of it."""
    old = text[start:end]
    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    while head and not old[head - 1].isspace():
        head -= 1
    tail = 0
    while tail < min(len(old), len(new)) - head and old[len(old) - tail - 1] == new[len(new) - tail - 1]:
        tail += 1
    while tail and not old[len(old) - tail].isspace():
        tail -= 1
    return start + head, end - tail, new[head : len(new) - tail]


def _anchored(text: str, start: int, end: int, new: str) -> tuple[str, str]:
    """``(old, new)`` with words around it added until ``old`` is somewhere in ``text`` exactly once."""
    a, b = start, end
    while (not text[a:b].strip() or text.count(text[a:b]) != 1) and (a > 0 or b < len(text)):
        if a > 0:
            a -= 1
            while a > 0 and not text[a - 1].isspace():
                a -= 1
        if b < len(text):
            b += 1
            while b < len(text) and not text[b].isspace():
                b += 1
        if b - a > dp.OLD_LIMIT:
            break
    return text[a:b], text[a:start] + new + text[end:b]


def propose(
    vault: Path, binding: Binding, record: MemoryRecord, sent: bytes, theirs: bytes | None, when: dt.datetime
) -> dp.Proposal | str:
    """The proposal ``theirs`` makes against ``sent`` (what Scout wrote for ``record``), or why there is none."""
    from scout.delegate_review import apply_note_edits, edit_audience
    from scout.kb.lint_config import load_lint_config

    if record.kind != "note":
        return "only a note's own text can be proposed"
    if theirs is None:
        return "it can't be read as text any more"
    if len(theirs) > len(sent) + MAX_GROWTH:
        return "it is too large to propose"
    try:
        was, now = sent.decode("utf-8"), theirs.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return "it isn't UTF-8 text"
    body = _body(record.text)
    top = was[: len(was) - len(body)]
    if not was.endswith(body) or not now.startswith(top):
        return "the lines Scout puts at its top were changed"
    changes = _changes(body, now[len(top) :])
    if changes is None:
        return "it is too large to propose"
    source = f"memory store {binding.name}"
    try:
        if len(changes) > dp.MAX_EDITS:
            raise dp.ProposalError("bad_field", "more changes than one note edit holds")
        # Placed in the whole note, as the review does: what is said once in the body may be in the frontmatter too.
        shift = len(record.text) - len(body)
        spans = [_narrowed(record.text, a + shift, b + shift, new) for a, b, new in changes]
        edits = [dict(zip(("old", "new"), _anchored(record.text, *span), strict=True)) for span in spans]
        made = dp.make(
            binding.delegate, "note_edit", {"path": record.path, "edits": edits, "reason": f"Edited in {source}"},
            now=when,
        )  # fmt: skip
        if apply_note_edits(record.text, made.body["edits"], record.path) != record.text[:shift] + now[len(top) :]:
            raise dp.ProposalError("bad_field", "the edits don't add up to what the agent wrote")
        # In the vault's own text, which may hold lines the agent isn't shown. Accepting checks all of it again.
        note = (vault / record.path).read_bytes().decode("utf-8")
        apply_note_edits(note, made.body["edits"], record.path)
        edit_audience(vault, binding.delegate, record.path, note)
        if not dp.record_path(record.path, load_lint_config(vault).log_globs):
            return made
    except (dp.ProposalError, RepoSyncError, OSError, UnicodeDecodeError):
        pass
    wrote = "\n".join(t for _a, _b, new in changes if (t := new.strip("\n")).strip())
    if not wrote:
        return "it only removes text, in a way a note edit can't"
    try:
        said = {"text": wrote, "source": f"{source}: written into {record.path}"}
        return dp.make(binding.delegate, "observation", said, now=when)
    except dp.ProposalError as e:
        return str(e).removeprefix("bad_field: ")


def digest(ref: str, proposal: dp.Proposal) -> str:
    """What the ledger knows a proposed change by: the same change to the same copy is asked about once."""
    said = json.dumps([ref, proposal.kind, proposal.body], sort_keys=True)
    return hashlib.sha256(said.encode("utf-8", "surrogatepass")).hexdigest()
