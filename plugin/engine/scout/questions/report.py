"""The questions document (design D6): what ``scoutctl questions list --json`` prints and the app decodes.

Open questions come from :mod:`scout.questions.collect`; the snoozes and the stoplist from
:mod:`scout.questions.state`; the owner's pending answers from :mod:`scout.questions.inbox`. An inbox entry waits
for the next run, so while it exists it replaces the question's own state. A scheduled run (``for_run``) gets no
question from a note its reader may not see: the same privacy gate ``scoutctl kb read`` applies.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from scout.questions import collect, inbox, markers, state
from scout.questions.collect import Found
from scout.questions.files import in_vault

SCHEMA_VERSION = 1
STALE_DAYS = 7
_WAITING = {"answer": "answered", "decide": "deciding", "dismiss": "dismissed"}


def _kinds() -> list[dict[str, Any]]:
    return [
        {"key": k.key, "label": k.label, "reasons": [{"key": r.key, "label": r.label} for r in k.reasons]}
        for k in markers.KINDS
    ]


def _stale(asked_at: str | None, today: date) -> bool:
    if not asked_at:
        return False
    try:
        return datetime.fromisoformat(asked_at).date() <= today - timedelta(days=STALE_DAYS)
    except ValueError:
        return False


def _asked_key(asked_at: str | None) -> tuple[int, Any]:
    """Oldest first by the instant (offsets differ), the raw string when it does not parse, no time last."""
    if not asked_at:
        return (2, "")
    try:
        when = datetime.fromisoformat(asked_at)
    except ValueError:
        return (1, asked_at)
    return (0, when if when.tzinfo else when.replace(tzinfo=UTC))


def _sort_key(q: dict[str, Any]) -> tuple[Any, ...]:
    return (
        q["due"] is None,
        q["due"] or "",
        _asked_key(q["asked_at"]),
        q["file"],
        q["line"] or 0,
    )


class _Gate:
    """Which passages a scheduled run's reader may see (``scoutctl kb read``'s gate), by vault-relative file."""

    def __init__(self, vault: Path, reader: str | None) -> None:
        from scout.kb.privacy import FULL_READERS, load_policy, reads_any
        from scout.kb.reader import resolve_reader

        self.vault = vault.resolve()
        self.reader = reader if reader is not None else resolve_reader(None, os.environ)
        self.reads = reads_any(self.reader)
        self.policy = load_policy(self.vault) if self.reads else None
        self.seen: dict[str, bool] = {}
        self.all = self.reader in FULL_READERS

    def allows(self, rel: str) -> bool:
        if not in_vault(rel):
            return False  # a hand-edited row naming a place outside the vault: never looked at
        if not self.reads:
            return False
        if rel not in self.seen:
            self.seen[rel] = self._check(rel)
        return self.seen[rel]

    def _check(self, rel: str) -> bool:
        from scout.kb.privacy import classify, decode_head, visible_to

        try:
            data = (self.vault / rel).read_bytes()
        except FileNotFoundError:
            return self.all  # a row whose note is gone (archived, renamed): no label is left to refuse
        except OSError:
            return False
        text = decode_head(data) if rel.lower().endswith(".md") else None
        assert self.policy is not None
        return visible_to(classify(rel, text, self.policy), self.reader, self.policy)


def _row(f: Found, today: date) -> dict[str, Any]:
    return {
        "id": f.id,
        "source": f.source,
        "kind": f.kind,
        "reason": f.reason,
        "question": f.question,
        "file": f.file,
        "line": f.line,
        "heading": f.heading,
        "passage": f.passage,
        "space": f.space,
        "about": f.about,
        "due": f.due.isoformat() if f.due else None,
        "asked_at": f.asked_at,
        "asked_by": f.asked_by,
        "stale": _stale(f.asked_at, today),
        "state": "open",
        "snoozed_until": None,
        "answer": None,
    }


def _entry_row(vault: Path, e: inbox.Entry) -> dict[str, Any]:
    """A question whose marker is gone but whose inbox entry a run has not yet removed."""
    try:
        kind = markers.kind_of(e.reason)
    except KeyError:
        kind = "unsorted"
    return {
        "id": e.id,
        "source": "digest" if e.reason == "digest" else "marker",
        "kind": kind,
        "reason": e.reason,
        "question": e.question,
        "file": e.file,
        "line": None,
        "heading": None,
        "passage": None,  # the marker is gone
        "space": collect.space_of_file(vault, e.file),  # so a space filter keeps the row
        "about": collect.tag_in(e.question),
        "due": None,
        "asked_at": None,
        "asked_by": None,
        "stale": False,
        "state": "open",
        "snoozed_until": None,
        "answer": None,
    }


def _scan(
    vault: Path, today: date, st: state.State, entries: Iterable[inbox.Entry]
) -> tuple[list[Found], list[collect.MalformedFound]]:
    """One pass over the vault. A digest row repeating a question already dismissed or waiting is left out: its
    marker is gone and its id differs from the marker's, so neither the stoplist nor the inbox would catch it."""
    known = [(r["id"], r["question"]) for r in st.stoplist] + [(e.id, e.question) for e in entries]
    settled = [text for qid, text in known if qid != markers.digest_id(text)]
    return collect.scan(vault, today, settled=settled)


def document(vault: Path, *, today: date, for_run: bool, reader: str | None = None) -> dict[str, Any]:
    """The whole document for ``vault`` as of ``today``; ``for_run`` drops questions from notes the run may not read."""
    st = state.load(vault)
    entries = {e.id: e for e in inbox.read(vault)}
    found, bad = _scan(vault, today, st, entries.values())

    rows: dict[str, dict[str, Any]] = {}
    reasked: list[dict[str, Any]] = []
    for f in found:
        if st.stopped(f.id) and f.id not in entries:
            dismissed = next(r["dismissed"] for r in st.stoplist if r["id"] == f.id)
            reasked.append({"id": f.id, "file": f.file, "line": f.line, "question": f.question, "dismissed": dismissed})
            continue
        rows[f.id] = _row(f, today)
    for e in entries.values():
        if e.id not in rows:
            rows[e.id] = _entry_row(vault, e)

    if for_run:
        # A question from a note the run's reader may not see is left out whole: its wording is as private as its text.
        gate = _Gate(vault, reader)
        rows = {k: r for k, r in rows.items() if gate.allows(r["file"])}
        reasked = [r for r in reasked if gate.allows(r["file"])]
        bad = [m for m in bad if gate.allows(m.file)]  # a malformed marker carries its note's text too

    for qid, row in rows.items():
        entry = entries.get(qid)
        until = st.snoozed_until(qid, today)
        if entry is not None:
            row["state"] = _WAITING[entry.verb]
            row["answer"] = {"text": entry.text if entry.verb == "answer" else None, "at": entry.at}
        elif until is not None:
            row["state"] = "snoozed"
            row["snoozed_until"] = until.isoformat()

    open_rows = sorted((r for r in rows.values() if r["state"] == "open"), key=_sort_key)
    snoozed = sorted((r for r in rows.values() if r["state"] == "snoozed"), key=_sort_key)
    waiting = sorted(
        (r for r in rows.values() if r["state"] not in ("open", "snoozed")),
        key=lambda r: (r["file"], r["line"] or 0, r["id"]),
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "kinds": _kinds(),
        "counts": {"open": len(open_rows), "snoozed": len(snoozed), "waiting": len(waiting)},
        "questions": [*open_rows, *snoozed, *waiting],
        "malformed": [{"file": m.file, "line": m.line, "text": m.text} for m in bad],
        "reasked": reasked,
    }


def stoplist(vault: Path, *, for_run: bool, reader: str | None = None) -> list[dict[str, str]]:
    """The dismissed questions (file and wording), for the plain list a run reads; never part of the JSON.

    ``for_run`` drops rows from notes the run's reader may not see, as :func:`document` does. A row whose note is
    gone (an archived daily file, a renamed note) stays for a reader that sees every file, so the question is
    still never asked again; a narrower reader loses it, since its label can no longer be read.
    """
    rows = state.load(vault).stoplist
    if for_run:
        gate = _Gate(vault, reader)
        rows = [r for r in rows if gate.allows(r["file"])]
    return rows


def format_text(doc: dict[str, Any], dismissed: list[dict[str, str]] | None = None) -> str:
    """Counts by reason and one line per open question; no passages (what a run reads).

    After the open ones, one short line per question a run must not ask again: snoozed, waiting in the answers
    inbox, and ``dismissed`` (the stoplist, see :func:`stoplist`), each group under its own heading.
    """
    c = doc["counts"]
    questions = doc["questions"]
    open_q = [q for q in questions if q["state"] == "open"]
    lines = [f"open {c['open']}, snoozed {c['snoozed']}, waiting {c['waiting']}"]
    by_reason: dict[str, int] = {}
    for q in open_q:
        by_reason[q["reason"]] = by_reason.get(q["reason"], 0) + 1
    if by_reason:
        lines.append("by reason: " + ", ".join(f"{k} {v}" for k, v in sorted(by_reason.items())))
    for q in open_q:
        due = f" (by {q['due']})" if q["due"] else ""
        where = f"{q['file']}:{q['line']}" if q["line"] else q["file"]
        lines.append(f"{q['id']}\t{q['reason']}\t{where}\t{q['question']}{due}")
    snoozed = [q for q in questions if q["state"] == "snoozed"]
    if snoozed:
        lines.append("snoozed (do not ask again):")
        lines += [f"{q['id']}\t{q['file']}\t{q['question']} (until {q['snoozed_until']})" for q in snoozed]
    waiting = [q for q in questions if q["state"] not in ("open", "snoozed")]
    if waiting:
        lines.append("waiting in the answers inbox (do not ask again):")
        lines += [f"{q['id']}\t{q['state']}\t{q['file']}\t{q['question']}" for q in waiting]
    listed = {q["id"] for q in waiting}
    stopped = [r for r in dismissed or [] if r["id"] not in listed]
    if stopped:
        lines.append("dismissed (never ask again, in any wording):")
        lines += [f"{r['file']}\t{r['question']}" for r in stopped]
    for r in doc["reasked"]:
        lines.append(f"reasked (on the stoplist, do not ask): {r['id']}\t{r['file']}:{r['line']}\t{r['question']}")
    for m in doc["malformed"]:
        lines.append(f"malformed: {m['file']}:{m['line']}\t{m['text']}")
    return "\n".join(lines)


def find(vault: Path, qid: str, today: date) -> Found | None:
    """The current question ``qid`` (open or snoozed), or None when no marker or digest row has that id now."""
    found, _bad = _scan(vault, today, state.load(vault), inbox.read(vault))
    return next((f for f in found if f.id == qid), None)
