"""A thread's dated feed of results, and its "running now" list.

Four sources, merged newest first: finished study notes, the thread's own finished Lab experiments, answered
questions, and timeline entries that found something (``research run``, or ``owner`` with a ``**Found:**``
bullet). Timeline entries tagged ``experiment`` and owner status changes are not results. Reading never writes.

Each item's ``refs`` are the notes behind it, as :mod:`scout.lab.refs` finds them: a study's and an experiment's
own note; the notes an answered question's text names; the notes a timeline entry's ``Evidence:`` bullet names and
then those its Found line does. The thread's own front page is never one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout.lab import paths
from scout.lab.model import Thread, TimelineEntry
from scout.lab.parser import parse_experiment
from scout.lab.refs import NoteRef, Notes, evidence_names, refs_in
from scout.lab.studies import PREREG_TYPE, STUDY_TYPE, StudyNote, first_sentence, iso_moment, plain

FEED_LIMIT = 50


@dataclass(frozen=True)
class FeedItem:
    kind: str
    id: str
    title: str
    headline: str
    verdict: str | None
    date: str | None
    ref: str | None
    refs: tuple[NoteRef, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "headline": self.headline,
            "verdict": self.verdict,
            "date": self.date,
            "ref": self.ref,
            "refs": [r.as_json() for r in self.refs],
        }


@dataclass(frozen=True)
class RunningItem:
    kind: str
    id: str
    title: str
    since: str | None
    ref: str | None

    def as_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id, "title": self.title, "since": self.since, "ref": self.ref}


@dataclass
class ThreadFeed:
    items: list[FeedItem] = field(default_factory=list)  # every item, sorted; callers cap at FEED_LIMIT
    in_progress: list[RunningItem] = field(default_factory=list)
    private: int = 0  # items and running lines left out as not visible
    names: dict[str, str] = field(default_factory=dict)  # evidence_names, what build read plain names with


def _order(moment: str | None) -> tuple[str, int, str]:
    """Sort key: later day first (reversed), a datetime above a bare date of the same day, undated last."""
    if not moment:
        return ("", 0, "")
    return (moment[:10], 1 if len(moment) > 10 else 0, moment)


def _bullet(entry: TimelineEntry, label: str) -> str | None:
    prefix = f"**{label}:**"
    for bullet in entry.bullets:
        if bullet.startswith(prefix):
            return bullet[len(prefix) :].strip()
    return None


def _run_refs(entry: TimelineEntry, links: Notes, names: dict[str, str]) -> list[NoteRef]:
    """The notes of the entry's ``Evidence:`` bullets (plain or bold), where a bare note name counts, then those
    of its Found line."""
    found: list[NoteRef] = []
    for bullet in entry.bullets:
        for label in ("Evidence:", "**Evidence:**"):
            if bullet.startswith(label):
                found += refs_in(bullet[len(label) :], links, names, bare=True)
    found += refs_in(_bullet(entry, "Found") or "", links, names)
    return found


def _experiment_note(vault: Path, thread: Thread, eid: str) -> tuple[str, dict[str, Any], str] | None:
    """``(rel, frontmatter, result sentence)`` of the experiment's note, or None when absent or unreadable."""
    path = paths.experiment_note(vault, thread.slug, eid)
    if path is None:
        return None
    try:
        rel = path.relative_to(vault).as_posix()
    except ValueError:
        return None
    try:
        exp = parse_experiment(thread.slug, path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        # The note exists but can't be read: the reader's visibility still decides whether the line shows.
        return rel, {}, ""
    return rel, exp.frontmatter, first_sentence(plain(exp.sections.get("Result", "")))


def build(
    vault: Path,
    thread: Thread,
    timeline: list[TimelineEntry],
    notes: list[StudyNote],
    visible: Callable[[str], bool],
    links: Notes | None = None,
) -> ThreadFeed:
    """The thread's feed for a reader who sees ``visible`` notes. Items carry ``refs`` only when ``links`` is given,
    which must answer for the same reader."""
    feed = ThreadFeed()
    if links is not None:
        feed.names = evidence_names(thread, links)
    front = paths.front_page(vault, thread.slug).relative_to(vault).as_posix()
    mine = [n for n in notes if n.thread == thread.slug]
    studies = [n for n in mine if n.type == STUDY_TYPE]
    items: list[FeedItem] = []
    running: list[RunningItem] = []

    def shown(rel: str) -> bool:
        if visible(rel):
            return True
        feed.private += 1
        return False

    def distinct(found: list[NoteRef]) -> tuple[NoteRef, ...]:
        return tuple(dict.fromkeys(r for r in found if r.path != front))

    def own(rel: str | None) -> tuple[NoteRef, ...]:
        ref = None if links is None or rel is None else links.ref(rel)
        return distinct([] if ref is None else [ref])

    def named(text: str | None) -> tuple[NoteRef, ...]:
        return distinct([] if links is None or not text else refs_in(text, links, feed.names))

    for n in studies:
        if n.status == "done" and shown(n.rel):
            items.append(FeedItem("study", n.sid, n.title, n.headline, n.verdict, n.date, n.rel, own(n.rel)))
        elif n.status == "running" and shown(n.rel):
            running.append(RunningItem("study", n.sid, n.title, n.since, n.rel))

    # Only studies this reader can see: a hidden result must not make a visible prereg vanish.
    begun = {n.sid for n in studies if n.status in ("done", "running")}
    started = {n.sid for n in studies if n.status in ("done", "running") and visible(n.rel)}
    for n in mine:
        if n.type != PREREG_TYPE or n.status != "registered" or n.sid in started:
            continue
        if n.sid in begun and not visible(n.rel):
            continue  # its hidden study is already counted in private once
        if shown(n.rel):
            running.append(RunningItem("prereg", n.sid, n.title, n.since, n.rel))

    for e in thread.experiments:
        if e.status not in ("done", "running"):
            continue
        note = _experiment_note(vault, thread, e.eid)
        if note is not None and not shown(note[0]):
            continue
        rel, fm, result = note if note is not None else (None, {}, "")
        if e.status == "done":
            date = iso_moment(fm.get("finished")) or iso_moment(e.when)
            headline = first_sentence(plain(e.note)) if e.note else result
            items.append(FeedItem("experiment", e.eid, e.title, headline, None, date, rel, own(rel)))
        else:
            running.append(
                RunningItem("experiment", e.eid, e.title, iso_moment(fm.get("started")) or iso_moment(e.when), rel)
            )

    for q in thread.answered:
        if q.status == "answered":
            headline = first_sentence(plain(q.note)) if q.note else ""
            items.append(FeedItem("question", q.qid, q.text, headline, None, iso_moment(q.when), None, named(q.note)))

    for entry in timeline:
        found = _bullet(entry, "Found")
        if not (entry.tag == "research run" or (entry.tag == "owner" and found)):
            continue
        did = _bullet(entry, "Did")
        title = first_sentence(plain(did)) if did else entry.tag
        moment = iso_moment(entry.stamp)
        headline = first_sentence(plain(found)) if found else ""
        refs = () if links is None else distinct(_run_refs(entry, links, feed.names))
        items.append(FeedItem("run", moment or entry.stamp, title, headline, None, moment, None, refs))

    feed.items = sorted(items, key=lambda i: _order(i.date), reverse=True)
    feed.in_progress = sorted(running, key=lambda r: _order(r.since), reverse=True)
    return feed


def results_since(items: list[FeedItem], as_of: str | None, covers: Collection[str]) -> int:
    """Dated items after ``as_of``'s day, plus same-day items that ``covers`` doesn't name. A same-day item that
    carries a time no later than a timed ``as_of`` came before it, so it is not counted either."""
    count = 0
    for item in items:
        if not item.date:
            continue
        if as_of is None or item.date[:10] > as_of[:10]:
            count += 1
        elif item.date[:10] == as_of[:10] and item.key not in covers:
            if len(item.date) > 10 and len(as_of) > 10 and item.date <= as_of:
                continue
            count += 1
    return count


def cover_digest(slug: str, item: FeedItem) -> str:
    """What ``standing_covers`` records for an item: a digest of the thread, the item's key and its title, so the
    front page, which readers who may not see a private study read raw (a delegate, an indexer), doesn't spell one
    out (review of #913). Study and experiment ids are short counters a reader could guess and check against a
    digest of the key alone (review of #976), so the title goes in too: the digest is as hard to guess as the
    private study's title is to a reader who can't open the note. A note whose file name spells out a short title
    gives it away. Bound to the thread, so the same item reads differently on each. An item retitled later the
    same day reads as new again, which only over-counts ``results_since``."""
    return hashlib.sha256(f"{slug}\0{item.key}\0{item.title}".encode()).hexdigest()[:16]


def covered_keys(thread: Thread, items: list[FeedItem]) -> set[str]:
    """The keys of ``items`` the page's ``standing_covers`` records: by :func:`cover_digest`, or by the key itself
    as #913 wrote them before the digest. Anything else in the list (not a list of strings) covers nothing."""
    raw = thread.frontmatter.get("standing_covers")
    if not isinstance(raw, list) or not all(isinstance(c, str) for c in raw):
        return set()
    recorded = set(raw)
    return {i.key for i in items if i.key in recorded or cover_digest(thread.slug, i) in recorded}


def standing(thread: Thread, items: list[FeedItem]) -> dict[str, Any] | None:
    """``{"text", "as_of", "results_since"}``, or None when the page has no ``## Where it stands`` or the section
    holds no text (an empty section says nothing, so it reads as missing)."""
    if thread.standing is None or not thread.standing.strip():
        return None
    as_of = iso_moment(thread.frontmatter.get("standing_as_of"))
    covers = covered_keys(thread, items)
    return {"text": thread.standing, "as_of": as_of, "results_since": results_since(items, as_of, covers)}
