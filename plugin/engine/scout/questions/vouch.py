"""The owner's answers, verified when a run reads them (review of #1086).

A run can write ``inbox/answers.md`` with its file tools: its own ``scoutctl questions done`` removes entries from
it, so neither run layer can protect the file. An entry a run wrote would read as the owner's answer, and the next
run would cite it as the owner's. So the owner's ``answer``, ``decide`` and ``dismiss`` (outside runs only) also
append one row to ``question-owner-acts.jsonl`` in the owner's record folder, beside the Lab's
(:mod:`scout.lab.vouch`), which no run can write. A run reads the entries through ``scoutctl questions answers``,
which gives it only those the record vouches for.

Each row holds the entry's :func:`key`, a hash of every field the inbox stores (id, verb, time, file, reason,
question, the owner's words), and the id and verb in plain to debug with. The words themselves aren't stored.

**What this doesn't cover:** the record is per Mac, so an entry the owner wrote on another clone of the vault reads
as unverified here; and an entry the owner types into the file by hand has no row either.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from scout.errors import LabError, QuestionError
from scout.questions.inbox import Entry

STORE_NAME = "question-owner-acts.jsonl"
_KEY_VERSION = "v1"


def key(entry: Entry) -> str:
    """An inbox entry's identity: every field :func:`scout.questions.inbox.render_entry` writes and ``parse`` reads
    back."""
    # Whitespace-collapsed, as the Lab's key is: the file keeps each field on one line (and the words as quoted
    # lines), so what is parsed back can differ from what was written only in its spacing.
    fields = (entry.id, entry.verb, entry.at, entry.file, entry.reason, entry.question, entry.text)
    raw = "\0".join((_KEY_VERSION, *(" ".join(f.split()) for f in fields)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def record(vault: Path, entry: Entry) -> None:
    """Vouch for ``entry`` before it is written (the owner's verbs only; they refuse a run first). Raises
    :class:`QuestionError` when the row can't be written: then the entry isn't written either."""
    from scout.lab import vouch

    row = {
        "at": datetime.now(UTC).isoformat(),
        "id": entry.id,
        "verb": entry.verb,
        "key": key(entry),
        "vault": hashlib.sha256(os.path.realpath(vault).encode("utf-8")).hexdigest()[:16],
    }
    try:
        vouch.append_row(row, STORE_NAME, what=f"{entry.verb} of {entry.id}")
    except LabError as exc:
        raise QuestionError(str(exc)) from None


def verified(entries: Iterable[Entry]) -> tuple[list[Entry], list[Entry], str | None]:
    """``entries`` split into those the owner's record vouches for and those it doesn't, and why the record couldn't
    be read (None when it could: a record that can't be read or trusted vouches for nothing)."""
    from scout.lab import vouch

    found = vouch.load(STORE_NAME)
    good: list[Entry] = []
    bad: list[Entry] = []
    for e in entries:
        (good if found.counts[key(e)] > 0 else bad).append(e)
    return good, bad, found.error
