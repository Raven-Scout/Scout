"""The word index: which notes hold which words, for the owner's own agent's searches (#940).

``scoutctl query search`` and ``scoutctl mcp serve`` answer plain words, not patterns, so they don't need to read
every note in scope to answer: this index does that once, and again only for the notes that changed. It is an SQLite
FTS5 table, made and kept up by the searches themselves; there is nothing to set up or run.

**Whose searches.** Only the owner's own agent's (``profile: owner``, trusted). How a word ranks depends on how many
notes hold it, so a narrower reader would learn something from an index that covers notes hidden from it. Every other
agent's search reads the notes in its own scope, as before.

**What it holds.** The words of the notes that agent may see, and no others: which note, which position, never the
text itself (the table is contentless), except its path and its names (title, aliases, first heading), which are kept
as written in lower case. Words and positions say much of what a note says, so the file is as private as
the notes are. Each agent has its own file, since ``never`` globs and scopes differ. A note is
labelled from the same bytes its words come from before it goes in. A note that is deleted, or that the agent may no
longer see, is taken out by the next search, and its words are cleared from the file (:func:`_forget`). Words edited
out of a note that is still there are never matched again, but stay in the file until FTS5 next merges them away or a
note is taken out.

**What it decides.** Only which notes to look at, in which order. The caller gives every search the files the agent may
see now, under the policy it has just loaded; a note not among them is never an answer, whatever the index holds. The
caller reads and labels each note again before it shows it. So no label is stored here, and new label rules or a new
policy need no rebuild: they change the files the caller gives.

**Where it is.** Beside the note index, in the owner's own folder on this computer, with the same checks and the same
protection from runs (:mod:`scout.kb.note_index`), in a file of its own: a search never waits for ``kb backlinks``, and
an engine that knows another version of one of them leaves the other alone. Deleting it is always safe. One of another
version is rebuilt (:data:`VERSION`), a damaged one is deleted and rebuilt once. When it can't be used at all (busy,
unwritable, a run, an SQLite older than 3.43 or without FTS5) :func:`search` gives None and the caller reads the notes.

**When it is behind.** The first search of a vault has every note to index. It takes the notes in its scope first, the
canonical ones before logs and archives, and answers from what it reached by its deadline. What is done is kept, so the
next search goes on from there, and a server goes on by itself (:func:`catch_up_later`).

**Ranking** (:func:`_rank`). Each word of the search counts by how rare it is, so the words of a question that every
note holds hardly count and no list of stop words is needed. For each word a note scores more for:

- the word itself than a longer word that starts with it (:func:`start_of`), and that more than a word with it inside;
- the word in its title, name, aliases or first heading, then in its path, then in its text (BM25);

and the note scores more when a whole name of its own is in the search (the page *about* a thing, before the pages that
mention it), when it holds more of the words, and for its folder. Notes that score the same come latest updated first.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout.kb import note_index, timing
from scout.kb.frontmatter import frontmatter_block
from scout.kb.note_index import Database, StatKey, stat_key
from scout.kb.privacy import Label, Policy, classify, decode_head, visible_to
from scout.kb.wikilinks import frontmatter_head_info
from scout.kb.word_forms import fold, spell_umlauts, spellings
from scout.plural import count

if TYPE_CHECKING:
    import os
    import sqlite3

# Bump when what a row holds, or how a note's words are taken, changes: every file is then built again.
# 4: words as word_forms.fold() writes them; 3: kana and Hangul kept whole; 2: a note's heading is one of its names
VERSION = 4
_TABLES = (
    "CREATE TABLE notes (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, mtime_ns INTEGER NOT NULL,"
    " ctime_ns INTEGER NOT NULL, size INTEGER NOT NULL, ino INTEGER NOT NULL, updated TEXT NOT NULL)",
    # every name a note goes by, folded, as its words joined by a space
    "CREATE TABLE names (name TEXT NOT NULL, id INTEGER NOT NULL, PRIMARY KEY (name, id)) WITHOUT ROWID",
    "CREATE INDEX names_id ON names (id)",
    "CREATE VIRTUAL TABLE words USING fts5(names, path, body, content='', contentless_delete=1,"
    " tokenize='unicode61 remove_diacritics 2')",
)
# Notes read and stored at a time: a search that runs out of time loses at most this many.
BATCH = 50
# The part of a search's time kept for the answer itself, once the index is as far as it gets.
ANSWER_S = 3.0
# Stored for a note that may still be being written, or couldn't be read: read again next time (as note_index does).
_UNSETTLED: StatKey = (-1, -1, -1, -1)

# How a word of the search is in a note: the word itself, the start of a longer word, inside one.
_WHOLE, _STARTS, _INSIDE = 1.0, 0.6, 0.4
_IN_NAME, _IN_PATH, _IS_ITS_NAME = 2.0, 1.0, 2.0
_LONGEST_NAME = 6  # words
_MIN_START = 3  # letters: "in" doesn't stand for every word that starts with it
_MAX_INSIDE = 50  # words of the vault that hold one word of the search inside them
_MAX_INSIDE_UNSPACED = 2000  # the same in a script without spaces, where nearly every note holds a run of its own
_COMMON_FROM = 50  # notes: in a smaller vault, a word in most notes can still be what was asked for

_WORD = re.compile(r"[^\W_]+")
_UMLAUT = re.compile("[äöü]")
# Scripts written without spaces between words, and Hangul, whose endings run on from the word: the index holds a
# whole run of them as one word.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]"
)
_LAST_UPDATED = re.compile(r"^last_updated:\s*[\"']?(\d{4}-\d{2}-\d{2})", re.MULTILINE)


@dataclass(frozen=True)
class Hit:
    path: str
    score: float


@dataclass(frozen=True)
class Found:
    """What :func:`search` found, best first, and how many of the notes in scope the index covers as they are now."""

    hits: list[Hit]
    covered: int
    all_current: bool  # every note the agent may see is indexed as it is now, not only those in scope


@dataclass(frozen=True)
class Notes:
    """The notes one agent may see now, as the caller's listing has them: what its index is kept in line with."""

    vault: Path  # resolved
    reader: str
    policy: Policy
    keys: Mapping[str, StatKey]
    first: Callable[[str], Any] = field(default=lambda rel: rel)  # the order to index them in

    @classmethod
    def listed(
        cls,
        vault: Path,
        reader: str,
        policy: Policy,
        files: Iterable[tuple[str, Label]],
        stats: Mapping[str, os.stat_result],
        first: Callable[[str], Any],
    ) -> Notes:
        keys = {rel: stat_key(stats[rel]) for rel, _label in files if rel.endswith(".md") and rel in stats}
        return cls(vault.resolve(), reader, policy, keys, first)


def _indexed(text: str) -> str:
    """``text`` as the index holds it: folded, and then its words with an umlaut again, spelled out ("mueller")."""
    low = unicodedata.normalize("NFC", text.lower())
    spelled = [spell_umlauts(w) for w in _WORD.findall(low) if _UMLAUT.search(w)]
    return "\n".join([fold(low), *([" ".join(spelled)] if spelled else [])])


def start_of(term: str) -> str:
    """What a longer word has to start with to count for ``term``: the term, less a plural or a verb's last s, so that
    "who leads" finds "lead", "leader" and "leading"."""
    return term[:-1] if len(term) > _MIN_START and term.endswith("s") and not term.endswith("ss") else term


def database(reader: str) -> Database:
    return Database(f"-words-{hashlib.sha256(reader.encode('utf-8')).hexdigest()[:16]}", VERSION, _TABLES)


# ----- keeping it in line with the notes --------------------------------------------------

_locks: dict[tuple[str, str], threading.Lock] = {}
_later: set[tuple[str, str]] = set()
_guard = threading.Lock()


def _lock(notes: Notes) -> threading.Lock:
    """One batch at a time per index in this process: two searches at once share the reading instead of doubling it."""
    with _guard:
        return _locks.setdefault((str(notes.vault), notes.reader), threading.Lock())


def _left(deadline: float | None) -> float:
    return math.inf if deadline is None else deadline - time.monotonic()


def _stored(con: sqlite3.Connection) -> dict[str, StatKey]:
    return {
        r[0]: (r[1], r[2], r[3], r[4]) for r in con.execute("SELECT path, mtime_ns, ctime_ns, size, ino FROM notes")
    }


def _drop(con: sqlite3.Connection, rel: str) -> None:
    row = con.execute("SELECT id FROM notes WHERE path = ?", (rel,)).fetchone()
    if row is not None:
        con.execute("DELETE FROM words WHERE rowid = ?", row)
        con.execute("DELETE FROM names WHERE id = ?", row)
        con.execute("DELETE FROM notes WHERE id = ?", row)


def _forget(con: sqlite3.Connection, gone: Sequence[str]) -> None:
    """Take out ``gone`` and clear their words from the file: FTS5 only marks a deleted row, and keeps its words until
    it next merges, which ``optimize`` makes it do now (freed pages are zeroed: ``secure_delete``)."""
    con.execute("BEGIN IMMEDIATE")
    for rel in gone:
        _drop(con, rel)
    con.execute("INSERT INTO words(words) VALUES ('optimize')")
    con.execute("COMMIT")


@dataclass(frozen=True)
class _Words:
    names: tuple[str, ...]  # as written
    body: str
    updated: str  # a day; empty when nothing was taken
    settled: bool


def _words_of(notes: Notes, rel: str) -> _Words:
    """What the index takes from one note: nothing from one that can't be read, or whose own bytes say this agent may
    not see it (it changed since the listing, which is then a step behind)."""
    from scout.kb.read import read_no_follow

    try:
        data = read_no_follow(notes.vault, rel)
    except OSError:
        return _Words((), "", "", False)
    if not visible_to(classify(rel, decode_head(data), notes.policy), notes.reader, notes.policy):
        return _Words((), "", "", False)
    mtime_ns = notes.keys[rel][0]
    settled = time.time_ns() - mtime_ns > note_index.RACY_WINDOW_NS
    if b"\x00" in data:  # binary: a search never reads one
        return _Words((), "", "", settled)
    text = data.decode("utf-8", errors="replace")
    _props, names = frontmatter_head_info(text)
    heading = _heading(text)
    said = _LAST_UPDATED.search(text[:4096])
    day = said.group(1) if said else datetime.fromtimestamp(mtime_ns / 1e9).date().isoformat()
    return _Words((*names, *([heading] if heading else [])), text, day, settled)


def _heading(text: str) -> str | None:
    """The first ``# `` heading after the frontmatter: the only title most notes have."""
    lines = text.removeprefix("\ufeff").splitlines()
    block = frontmatter_block(lines)
    body = lines if block is None else lines[len(block) + 2 :]
    return next((line[2:].strip() for line in body if line.startswith("# ")), None)


def _store(con: sqlite3.Connection, notes: Notes, rel: str, words: _Words) -> None:
    _drop(con, rel)
    key = notes.keys[rel] if words.settled else _UNSETTLED
    note_id = con.execute(
        "INSERT INTO notes (path, mtime_ns, ctime_ns, size, ino, updated) VALUES (?, ?, ?, ?, ?, ?)",
        (rel, *key, words.updated),
    ).lastrowid
    if not words.updated:  # nothing was taken from it, its path included
        return
    names = {" ".join(_WORD.findall(fold(n))) for name in (*words.names, Path(rel).stem) for n in spellings(name)} - {
        ""
    }
    con.executemany("INSERT INTO names VALUES (?, ?)", [(n, note_id) for n in names])
    con.execute(
        "INSERT INTO words (rowid, names, path, body) VALUES (?, ?, ?, ?)",
        (note_id, *map(_indexed, ("\n".join(words.names), rel.removesuffix(".md"), words.body))),
    )


def _catch_up(con: sqlite3.Connection, notes: Notes, want: Iterable[str], deadline: float | None) -> int:
    """Bring the rows of ``want`` in line with ``notes``, and drop every row not in ``notes``; the number re-read."""
    stored = _stored(con)
    gone = [rel for rel in stored if rel not in notes.keys]
    if gone:
        # A batch stuck on a slow file holds the lock: a search then goes on without this, which only the file needs
        # (no note outside its scope is ever an answer), and the next one does it.
        left = _left(deadline)
        if _lock(notes).acquire(timeout=-1 if left == math.inf else max(0.0, left)):
            try:
                _forget(con, gone)
            finally:
                _lock(notes).release()
    todo = sorted((rel for rel in want if stored.get(rel) != notes.keys[rel]), key=notes.first)
    reread = 0
    lock = _lock(notes)
    for i in range(0, len(todo), BATCH):
        left = _left(deadline)
        if left <= 0 or not lock.acquire(timeout=-1 if left == math.inf else left):
            break
        try:
            now = _stored(con)  # another search may have been here since
            batch = [rel for rel in todo[i : i + BATCH] if now.get(rel) != notes.keys[rel]]
            read: list[tuple[str, _Words]] = []
            for rel in batch:
                if _left(deadline) <= 0:
                    break
                read.append((rel, _words_of(notes, rel)))
            if read:
                con.execute("BEGIN IMMEDIATE")
                for rel, words in read:
                    _store(con, notes, rel, words)
                con.execute("COMMIT")
            reread += len(read)
        finally:
            lock.release()
        time.sleep(0.001)  # let a search waiting for the lock have it
    return reread


def catch_up_later(notes: Notes, log: Callable[[str], None] | None = None) -> None:
    """Index what is left of ``notes`` on a thread of its own; nothing when one is at it already."""
    key = (str(notes.vault), notes.reader)
    with _guard:
        if key in _later:
            return
        _later.add(key)

    def run() -> None:
        begun = time.monotonic()
        try:
            reread = _with_words(notes, "index-later", lambda con: _catch_up(con, notes, notes.keys, None))
        finally:
            with _guard:
                _later.discard(key)
        if log is not None:
            took = round((time.monotonic() - begun) * 1000)
            log(
                f"couldn't index the notes in {took}ms"
                if reread is None
                else f"indexed {count(reread, 'note')} in {took}ms"
            )

    # A daemon: it must not hold up the server's exit. Every batch it finished is kept.
    threading.Thread(target=run, name="scout-words", daemon=True).start()


def _with_words(notes: Notes, what: str, run: Callable[[sqlite3.Connection], Any]) -> Any:
    def prepared(con: sqlite3.Connection) -> Any:
        con.execute("PRAGMA secure_delete = ON")
        con.execute("PRAGMA temp_store = MEMORY")
        return run(con)

    return note_index._with_index(notes.vault, what, prepared, database(notes.reader))


# ----- searching ----------------------------------------------------------------------------


def search(
    notes: Notes,
    text: str,
    terms: Sequence[str],
    scope: Sequence[str],
    weight: Callable[[str], float],
    deadline: float | None = None,
) -> Found | None:
    """The notes of ``scope`` (paths among ``notes``) that hold ``terms``, best first; None when there is no index to
    use. ``text`` is the search as asked, ``weight`` what a note's folder multiplies its score by. The index is first
    brought in line with the notes in scope, for as long as ``deadline`` allows (less :data:`ANSWER_S`)."""
    within = {rel for rel in scope if rel in notes.keys}

    def run(con: sqlite3.Connection) -> Found:
        reread = _catch_up(con, notes, within, None if deadline is None else deadline - ANSWER_S)
        con.execute("BEGIN")
        with timing.phase("rank"):
            stored = _stored(con)
            covered = sum(1 for rel in within if stored.get(rel) in (notes.keys[rel], _UNSETTLED))
            behind = any(stored.get(rel) not in (key, _UNSETTLED) for rel, key in notes.keys.items())
            hits = _rank(con, text, terms, within, weight) if stored else []
        con.execute("COMMIT")
        timing.note(words="index", indexed=reread)
        return Found(hits, covered, not behind)

    found: Found | None = _with_words(notes, "words", run)
    return found


def _phrase(term: str, *, start: bool = False) -> str:
    """``term`` in every form the index may hold it in, as a query; with ``start``, words that start with it."""
    ways = ['"' + form.replace('"', '""') + '"' + (" *" if start else "") for form in spellings(term)]
    return ways[0] if len(ways) == 1 else "(" + " OR ".join(ways) + ")"


def _matches(con: sqlite3.Connection, query: str) -> dict[int, float]:
    """Each matching note, with its BM25 as a share of the best one's (0 to 1). Only the share is used: BM25 also holds
    how rare the word is, from a count of notes that a contentless table never lowers when a row is deleted, so it
    drifts as notes change (:func:`_rarity` counts the notes there are)."""
    found = con.execute("SELECT rowid, -bm25(words) FROM words WHERE words MATCH ?", (query,)).fetchall()
    top = max((score for _id, score in found), default=0.0)
    return {i: score / top if top > 0 else 1.0 for i, score in found}


def _holding(con: sqlite3.Connection, term: str) -> list[str]:
    """The words of the vault that hold ``term`` inside them, as a query; empty when none does."""
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.vocabulary USING fts5vocab('main', 'words', 'row')")
    most = _MAX_INSIDE_UNSPACED if _UNSPACED.search(term) else _MAX_INSIDE
    forms = spellings(term)
    inside = " OR ".join(["instr(term, ?)"] * len(forms))
    found = con.execute(f"SELECT term FROM temp.vocabulary WHERE {inside} ORDER BY doc DESC LIMIT ?", (*forms, most))
    return [_phrase(w) for (w,) in found]


def _rarity(notes: int, holding: int) -> float:
    return math.log(1 + (notes - holding + 0.5) / (holding + 0.5))


def _rank(
    con: sqlite3.Connection,
    text: str,
    terms: Sequence[str],
    within: set[str],
    weight: Callable[[str], float],
) -> list[Hit]:
    rows = {r[0]: r[1:] for r in con.execute("SELECT id, path, updated FROM notes")}
    total = len(rows)
    score: dict[int, float] = {}
    held: dict[int, float] = {}  # the rarity of the words each note holds
    asked = 0.0
    whole = {t: _matches(con, _phrase(t)) for t in terms}
    rare = [t for t in terms if len(whole[t]) <= total / 2]

    def add(term: str) -> None:
        nonlocal asked
        ways = [(_WHOLE, _phrase(term), whole[term])]
        if len(term) >= _MIN_START:
            query = _phrase(start_of(term), start=True)
            ways.append((_STARTS, query, _matches(con, query)))
        if (len(term) >= _MIN_START and not ways[-1][2]) or _UNSPACED.search(term):
            inside = _holding(con, term)
            if inside:
                query = "(" + " OR ".join(inside) + ")"
                ways.append((_INSIDE, query, _matches(con, query)))
        best: dict[int, float] = {}
        for share, query, hits in ways:
            if not hits:
                continue
            rarity = _rarity(total, len(hits))
            named = {i for (i,) in con.execute("SELECT rowid FROM words WHERE words MATCH ?", (f"names : {query}",))}
            in_path = {i for (i,) in con.execute("SELECT rowid FROM words WHERE words MATCH ?", (f"path : {query}",))}
            for i, bm25 in hits.items():
                value = share * rarity * (bm25 + _IN_NAME * (i in named) + _IN_PATH * (i in in_path))
                best[i] = max(best.get(i, 0.0), value)
        if not best:
            return
        rarity = _rarity(total, len(best))
        asked += rarity
        for i, value in best.items():
            score[i] = score.get(i, 0.0) + value
            held[i] = held.get(i, 0.0) + rarity

    # A word that most notes hold says nothing about which one was meant, unless no other word of the search is in a
    # note in scope: a misspelled or unknown word must not hide the notes that hold the rest.
    common = [t for t in terms if t not in rare] if total >= _COMMON_FROM else []
    for term in terms:
        if term not in common:
            add(term)
    if not any(rows[i][0] in within for i in score):
        for term in common:
            add(term)
    for i, bonus in _by_name(con, text, whole, total).items():
        if i in score:
            score[i] += _IS_ITS_NAME * bonus

    out = []
    for i, value in score.items():
        rel, updated = rows[i]
        if rel in within:
            share = held[i] / asked if asked else 1.0
            points = value * (0.2 + 0.8 * share) * weight(rel)
            out.append((Hit(rel, round(points, 2)), updated))
    top = max((hit.score for hit, _updated in out), default=0.0) or 1.0
    out.sort(key=lambda h: h[0].path)
    # Scores within a hundredth of the best one's are the same score: the latest updated comes first among those.
    out.sort(key=lambda h: (round(h[0].score / top, 2), h[1]), reverse=True)
    return [hit for hit, _updated in out]


def _by_name(
    con: sqlite3.Connection, text: str, whole: Mapping[str, Mapping[int, float]], total: int
) -> dict[int, float]:
    """The notes one of whose names is in ``text`` word for word, each with the rarity of that name's words."""
    words = _WORD.findall(fold(text))
    phrases = {" ".join(words[i : i + n]) for n in range(1, _LONGEST_NAME + 1) for i in range(len(words) - n + 1)}
    if not phrases:
        return {}
    rarity = {}
    for word in set(words):
        holding = whole[word] if word in whole else _matches(con, _phrase(word))
        rarity[word] = _rarity(total, len(holding)) if holding else 0.0
    out: dict[int, float] = {}
    for name in phrases:
        value = sum(rarity[w] for w in name.split())
        for (i,) in con.execute("SELECT id FROM names WHERE name = ?", (name,)):
            out[i] = max(out.get(i, 0.0), value)
    return out
