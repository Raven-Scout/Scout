"""What accepting each waiting proposal would do, and whether a batch may do it (bulk review, P1).

Worked out from the proposals whenever they are listed, never stored:

- ``landing``: where accepting it writes (:data:`LANDINGS`);
- ``bulk``: whether a batch may accept its kind at all. A note edit never: it changes the owner's prose. Nor a
  document: it is too long to judge from a row, and may replace a note. Nor a comment or an op for an earlier day's
  file, which can only be rejected;
- ``holds``: why this one needs a look of its own (:data:`HOLDS`). Any one keeps it out of a bulk accept.

A held item can still be accepted on its own, or rejected in bulk. The exception is ``secret_like``, which accept
refuses too.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_apply as da
from scout import delegate_inbox as di
from scout import delegate_proposals as dp
from scout import delegate_records as records_mod
from scout import delegate_review as dr

LANDINGS = ("private_note", "comment", "op", "edit", "document")
HOLDS = (
    "look_alikes",  # a word that mixes scripts, or stands in another script than the text around it
    "escaped",  # a character that isn't printable ASCII, a letter or common typography
    "long",  # over LONG characters
    "secret_like",  # the shape of a credential
    "claim_marks",  # Scout's own verification markers or citation form, or a web address as its source
    "angle_bracket",  # a comment with a "<"
    "duplicate",  # the same text as another waiting item, or as an accepted note from the same delegate
    "burst",  # one of more than BURST_MAX proposals taken from its delegate within an hour
    "warm_up",  # its delegate has fewer than WARM_UP decisions the owner made one at a time
)
LONG = 2000
BURST_MAX = 20
BURST_SPAN = dt.timedelta(hours=1)
WARM_UP = 10
FIRST_LINE = 100
# Dashes, curly quotes, the ellipsis, bullets, × ° € £ ¥ and the arrows block: model-written text is full of them.
_TYPOGRAPHY = frozenset("\u2010\u2011\u2012\u2013\u2014\u2015\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f"
                        "\u2026\u2022\u2023\u25e6\u00d7\u00b0\u20ac\u00a3\u00a5") | {
    chr(c) for c in range(0x2190, 0x2200)
}  # fmt: skip
_MARKERS = re.compile(r"\[\s*(?:verified|single-source|unverified|speculative|stale|contradicted)\b[^\]]*\]", re.I)
_CITATION = re.compile(r"\bper\s+\[[^\]]+\]", re.I)
_ADDRESS = re.compile(r"://|\bwww\.", re.I)


@dataclass
class Classed:
    """One waiting item, and what accepting it would do."""

    item: dr.Item
    landing: str
    bulk: bool
    holds: list[str]
    first_line: str  # what a one-line row shows, from the shown text
    more_text: bool  # whether the text holds more than first_line
    task: str | None = None  # the task a comment or an op is about, as today's file has it
    args: dict[str, Any] | None = None  # an op's own values: dates, times, minutes
    subject: str | None = None  # the note it would be filed under (P3; nothing sets it yet)
    mac: str = field(default="", repr=False)  # the signed record's HMAC of its copy; never printed

    @property
    def ready(self) -> bool:
        return self.bulk and not self.holds

    def to_json(self) -> dict[str, Any]:
        return {
            **self.item.to_json(),
            "landing": self.landing,
            "bulk": self.bulk,
            "holds": self.holds,
            "first_line": self.first_line,
            "more_text": self.more_text,
            "task": self.task,
            "args": self.args,
            "subject": self.subject,
        }


def landing_of(proposal: dp.Proposal) -> str:
    if proposal.kind == "observation":
        return "private_note"
    if proposal.kind == "note_edit":
        return "edit"
    if proposal.kind == "document":
        return "document"
    return "comment" if proposal.body["op"] in da.HELD_OPS else "op"


def escaped(text: str) -> bool:
    """Whether ``text`` holds a character the owner should look at: none of printable ASCII, a newline, a letter
    that draws as one, or :data:`_TYPOGRAPHY`. A space other than U+0020 always does."""
    return any(
        not (ch == "\n" or " " <= ch <= "~" or ch in _TYPOGRAPHY or dr.shown(ch) == ch) for ch in text if ch != "\\"
    )


def claim_marks(text: str) -> list[str]:
    """Each verification marker or citation in the KB's own form that ``text`` holds."""
    return [m.group(0) for rx in (_MARKERS, _CITATION) for m in rx.finditer(text)]


def _normal(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _own_text(proposal: dp.Proposal) -> str:
    body = proposal.body
    return str(body.get("text") or body.get("args", {}).get("comment") or "")


def _accepted_texts(vault: Path, applied: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """The normalised text of each observation accepted from one delegate, as its note holds it now."""
    found = set()
    for entry in applied.values():
        if entry.get("kind") == "observation" and entry.get("outcome") == "accepted":
            quoted = dr.quoted_text(vault, entry)
            if quoted is not None:
                found.add(_normal(quoted))
    return found


def _stamped(value: object) -> dt.datetime | None:
    text = str(value)
    return dt.datetime.fromisoformat(text) if di._STAMP_RE.match(text) else None


def burst_ulids(taken: Mapping[str, Mapping[str, str]]) -> set[str]:
    """The proposals taken within an hour of each other in a group of more than :data:`BURST_MAX`."""
    times = sorted((at, u) for u, e in taken.items() if (at := _stamped(e.get("at"))) is not None)
    out: set[str] = set()
    for i in range(len(times) - BURST_MAX):
        if times[i + BURST_MAX][0] - times[i][0] <= BURST_SPAN:
            out.update(u for _at, u in times[i : i + BURST_MAX + 1])
    return out


def _single_decision(entry: Mapping[str, Any]) -> bool:
    """Whether the owner decided this one by itself: accepted (undone since or not), rejected, or applied by them.
    A batch's decisions, an expiry and what apply did on its own don't count."""
    if entry.get("batch") is not None:
        return False
    outcome = entry.get("outcome")
    if outcome in ("accepted", "rejected") or entry.get("by") == "owner":
        return True
    return outcome == "reverted" and (entry.get("kind") is not None or entry.get("op") in da.HELD_OPS)


def warmed_up(state: di.InboxState, records: records_mod.Records, delegate: str) -> bool:
    """Whether the owner has decided :data:`WARM_UP` of this delegate's proposals one at a time.

    The state forgets a decision after 90 days, so ``records.warm`` remembers that a delegate got there
    (:func:`note_warm`). That counts only for the inbox as it is linked now: one linked again starts over."""
    link, since = state.inboxes.get(delegate), records.warm.get(delegate)
    if since is not None and link is not None and since >= link.linked_at:
        return True
    return sum(_single_decision(e) for e in state.applied.get(delegate, {}).values()) >= WARM_UP


def note_warm(state: di.InboxState, records: records_mod.Records, when: dt.datetime) -> bool:
    """Remember each delegate that is past the warm-up; whether anything was new (the caller saves)."""
    new = [d for d in state.applied if warmed_up(state, records, d)]
    new = [d for d in new if d in state.inboxes and records.warm.get(d, "") < state.inboxes[d].linked_at]
    for d in new:
        records.warm[d] = di._stamp(when)
    return bool(new)


def _first_line(item: dr.Item, landing: str, task: str | None, edits: int) -> tuple[str, bool]:
    if landing == "op":
        return task or "(the task isn't in today's file)", False
    if landing == "edit":
        return f"{edits} replacement{'' if edits == 1 else 's'}", True
    first, _, rest = item.text.partition("\n")
    if landing == "comment" or len(first) <= FIRST_LINE:  # a comment's whole text: sending runs will read it
        return first, bool(rest)
    return first[:FIRST_LINE] + "...", True


def _tasks(vault: Path, dates: Iterable[str]) -> dict[str, str]:
    out = {}
    for date in set(dates):
        data = da._read_plain(vault, da._daily_rel(date))
        out[date] = data.decode("utf-8", "replace") if data is not None else ""
    return out


def classify(
    vault: Path, state: di.InboxState, records: records_mod.Records, found: Sequence[tuple[dp.Proposal, str]]
) -> list[Classed]:
    """Each of ``found`` (:func:`scout.delegate_review.waiting`, of every delegate, or duplicates are missed) with
    its landing and holds, in ULID order. Reads; writes nothing."""
    today = da._today(vault)
    delegates = {p.delegate for p, _ in found}
    accepted = {d: _accepted_texts(vault, state.applied.get(d, {})) for d in delegates}
    burst = {d: burst_ulids(state.taken.get(d, {})) for d in delegates}
    warm = {d: warmed_up(state, records, d) for d in delegates}
    texts = Counter(_normal(t) for p, _ in found if (t := _own_text(p)))
    files = _tasks(vault, (p.body["date"] for p, _ in found if "date" in p.body))
    out: list[Classed] = []
    for proposal, status in sorted(found, key=lambda f: f[0].id):
        who, body, landing = proposal.delegate, proposal.body, landing_of(proposal)
        item = dr.item_of(vault, proposal, status)
        words, own = dr.texts(proposal), _normal(_own_text(proposal))
        whole = "\n".join(words)
        why = {
            "look_alikes": bool(item.look_alikes),
            "escaped": any(escaped(t) for t in words),
            "long": sum(map(len, words)) > LONG,
            "secret_like": dr.secret_like(proposal),
            "claim_marks": bool(claim_marks(whole) or _ADDRESS.search(str(body.get("source", "")))),
            "angle_bracket": landing == "comment" and "<" in whole,
            "duplicate": bool(own) and (texts[own] > 1 or own in accepted[who]),
            "burst": proposal.id in burst[who],
            "warm_up": not warm[who],
        }
        task = da._task(files[body["date"]], body["tag"]) if "date" in body else None
        title = dr.shown(task.title) if task is not None else None
        first, more = _first_line(item, landing, title, len(body.get("edits", [])))
        out.append(
            Classed(
                item=item,
                landing=landing,
                bulk=landing == "private_note" or (landing in ("comment", "op") and body["date"] == today),
                holds=[h for h in HOLDS if why[h]],
                first_line=first,
                more_text=more,
                task=title,
                args=dict(body["args"]) if landing == "op" else None,
                mac=str(state.taken[who][proposal.id]["mac"]),
            )
        )
    return out


def tally(vault: Path, state: di.InboxState, when: dt.datetime) -> dict[str, dict[str, Any]]:
    """For health and ``delegate status``: per delegate, how many of each kind wait, how many a batch could take and
    how many are held. Counts only."""
    out: dict[str, dict[str, Any]] = {}
    for c in classify(vault, state, records_mod.load(vault), list(dr.waiting(vault, state, when))):
        row = out.setdefault(c.item.delegate, {"kinds": {}, "bulk_ready": 0, "held": 0})
        row["kinds"][c.item.kind] = row["kinds"].get(c.item.kind, 0) + 1
        row["bulk_ready"] += c.ready
        row["held"] += c.bulk and bool(c.holds)
    return out
