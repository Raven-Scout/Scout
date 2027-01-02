"""The note index: one derived SQLite file per vault, outside it, in the owner's own folder (#940).

Before it, ``kb backlinks`` read and parsed every note in the vault on each call, and every graph
command (``kb related``, ``traverse``, ``entity``, ``query`` ...) rebuilt the ontology from the
frontmatter of every KB note. The index keeps what those calls derive, so a call reads only the
notes that changed since the last one.

**What it holds.**

- ``notes``: every markdown note the vault's file walk lists, keyed by its path and its stat key
  (mtime, ctime, size, inode: the privacy index's key), and whether it is linkable (readable, no NUL
  byte).
- ``keys``: every spelling a ``[[link]]`` can name a note by (:func:`~scout.kb.wikilinks.path_keys_for_md`),
  with the ones that make a bare ``[[stem]]`` ambiguous marked.
- ``links``: each note's body wikilinks as written (target, normalized target, line, section).
  They are resolved when queried, against the notes the reader sees, by
  :func:`~scout.kb.wikilinks.resolve_target`: the resolver the property-graph export uses, so the two
  always agree.
- ``graphs``: the ontology the owner loads, entities and resolved
  relationships, under a fingerprint of every input the load reads: each KB note's path and stat key,
  the schema's bytes, the privacy policy, and the engine's version. It is stored by the second load
  in a row that sees the same inputs, so a vault edited between every call never pays to store one.

**Privacy.** The link tables store no labels: every backlinks query takes them from
:func:`~scout.kb.read.all_labels` (the privacy index), exactly as the uncached path does, and filters
sources, targets and candidate notes by what the reader sees. A stored graph does keep each entity's
``_label`` as its load computed it; the fingerprint covers what that label is derived from (the
notes' stat keys, the policy, the classifier's version), and only the owner, who sees every
label, is ever given one. Any other reader's graph, ``autonomous`` included, is never stored.

**Where it is.** The file holds private notes' link targets and frontmatter, and the owner's engine
writes it, so it is never in the vault, where a run could link, swap or plant the files it opens.
It is ``~/.local/state/scout/scout-note-index/<key>.sqlite`` under the account's home (:func:`index_path`;
the key is a hash of the vault's real path), a folder both of the run gate's layers protect
(:data:`~scout.kb.hook_paths.NOTE_INDEX_NAME`), the kernel's run profile denying its reads too. A run
never uses it: in a scheduled run or a sandbox every call answers uncached, as before the index
(:func:`in_a_run`). The folder and the file are opened without following a link and must be the
owner's (the file with no other name), the file is 0600, and there is no WAL: SQLite opens a WAL's
``-wal`` and ``-shm`` by name at every statement.

**Freshness and failure.** Rows are refreshed on each query for the notes whose stat key changed, and
dropped for notes that are gone. A note modified in the last two seconds is re-read on the next call
too (the privacy index's racy window). The file is derived data: deleting it is always safe. One
written by another schema version is rebuilt; a corrupt one is deleted and rebuilt once, and if that
fails too the caller gets ``None`` and computes the answer without the index. The owner's commands and
the app may query at once: SQLite's file locks order them, and a call waits at most
:data:`BUSY_TIMEOUT_MS` for another before it falls back to the uncached path.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import stat
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout import __version__
from scout.kb import owner_folder, timing
from scout.kb.privacy import CLASSIFIER_VERSION, Label, Policy, visible_to
from scout.kb.wikilinks import (
    LinkAggregate,
    body_links,
    frontmatter_head_info,
    is_ambiguous,
    norm_target,
    path_keys_for_md,
    resolve_target,
    stem_keys,
)

if TYPE_CHECKING:
    import sqlite3

    from scout.kb.ontology import KnowledgeGraph

# The journal files SQLite may make beside the index: the rollback journal, and a WAL's (never made: no WAL).
_SIDES = ("-journal", "-wal", "-shm")
# PRAGMA user_version of the tables below; a file holding another is emptied and rebuilt.
SCHEMA_VERSION = 2  # 2: a link in another script has a normalized key
# How long a writer waits for another process's write before the call computes its answer uncached.
BUSY_TIMEOUT_MS = 1500
# A note modified this recently is re-read on the next call too (as the privacy index does).
RACY_WINDOW_NS = 2_000_000_000
# Bump when what a graph snapshot holds, or how load() builds it, changes without an engine release.
GRAPH_FORMAT = 3  # 2: the parsed schema is stored too; 3: notes and note_relationships
# Stat key stored for a note read inside the racy window: it never matches, so the note is read again.
_UNSETTLED = (-1, -1, -1, -1)
# SQLite's default limit on bound parameters is 999 in older builds.
_CHUNK = 500

_TABLES = (
    "CREATE TABLE notes (path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL,"
    " size INTEGER NOT NULL, ino INTEGER NOT NULL, ok INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE TABLE keys (key TEXT NOT NULL, path TEXT NOT NULL, stem INTEGER NOT NULL,"
    " PRIMARY KEY (key, path)) WITHOUT ROWID",
    "CREATE INDEX keys_path ON keys (path)",
    "CREATE TABLE links (src TEXT NOT NULL, ord INTEGER NOT NULL, target TEXT NOT NULL, norm TEXT NOT NULL,"
    " line INTEGER NOT NULL, section TEXT NOT NULL, PRIMARY KEY (src, ord)) WITHOUT ROWID",
    "CREATE INDEX links_target ON links (target)",
    "CREATE INDEX links_norm ON links (norm)",
    "CREATE TABLE graphs (name TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, data TEXT NOT NULL) WITHOUT ROWID",
)

StatKey = tuple[int, int, int, int]


@dataclass(frozen=True)
class Database:
    """One of the derived SQLite files a vault has in the owner's folder: what its name ends in, and its tables."""

    suffix: str
    version: int  # its PRAGMA user_version: a file holding another is emptied and rebuilt
    tables: tuple[str, ...]


NOTES = Database("", SCHEMA_VERSION, _TABLES)


class Unavailable(Exception):
    """The index can't be used for this call (busy, unwritable, a link in the way): compute uncached."""


def index_path(vault: Path, db: Database = NOTES) -> Path:
    """Where ``vault``'s (resolved) index is: in the owner's own folder (:mod:`scout.kb.owner_folder`)."""
    from scout.kb.hook_paths import NOTE_INDEX_NAME

    return owner_folder.folder_path(NOTE_INDEX_NAME) / _file_name(vault, db)


def _file_name(vault: Path, db: Database) -> str:
    return f"{owner_folder.vault_key(vault)}{db.suffix}.sqlite"


def stat_key(st: os.stat_result) -> StatKey:
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


_SQLITE_CORRUPT = 11
_SQLITE_NOTADB = 26


def _corrupt(e: Exception) -> bool:
    """Whether SQLite says the file itself is damaged, as opposed to busy, read-only, full or unopenable.

    Only damage is worth deleting the file for: other processes may hold it open, and an I/O or
    permission error says nothing is wrong with what is in it.
    """
    code = getattr(e, "sqlite_errorcode", None)
    if code is not None:
        return code & 0xFF in (_SQLITE_CORRUPT, _SQLITE_NOTADB)
    text = str(e).lower()
    return "malformed" in text or "not a database" in text


def _remove(vault: Path, db: Database) -> bool:
    """Delete the index and any journal beside it; False when one of them can't be deleted."""
    from scout.kb.hook_paths import NOTE_INDEX_NAME

    name = _file_name(vault, db)
    try:
        fd, _path = owner_folder.open_owner_folder(NOTE_INDEX_NAME)
        try:
            for n in (name, *(name + s for s in _SIDES)):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(n, dir_fd=fd)
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


def _own(st: os.stat_result) -> bool:
    """Whether a file is the index's alone: a regular file, this user's, with no other name.

    A hard link is not a symlink: ``O_NOFOLLOW`` lets it through. Through one, the index's chmod,
    writes and schema rebuild would land on another file of the user's (a script, a config,
    another database) and copy private rows to a path nothing watches.
    """
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()


def _check_sides(folder: int, name: str) -> None:
    """Raise :class:`Unavailable` unless each journal file beside the index (:data:`_SIDES`) that exists is its own
    (:func:`_own`: a regular file, this user's, with no other name). Their mode isn't checked: SQLite makes a journal
    with the database's own mode, and the folder is 0700."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for side in (name + s for s in _SIDES):
        try:
            if not _own(os.stat(side, dir_fd=folder, follow_symlinks=False)):  # a link, FIFO or folder: never opened
                raise Unavailable("not the index's own file")
            fd = os.open(side, flags, dir_fd=folder)
        except FileNotFoundError:
            continue
        try:
            if not _own(os.fstat(fd)):
                raise Unavailable("not the index's own file")
        finally:
            os.close(fd)


def _connect(vault: Path, db: Database = NOTES) -> sqlite3.Connection:
    """An open connection to ``vault``'s index, of this schema version, made or emptied as needed.

    The folder is the owner's own, reached without following a link (:func:`~scout.kb.owner_folder.open_owner_folder`);
    the file is opened through it, must be the index's own (:func:`_own`), and is narrowed to 0600 before SQLite
    opens it by name. What binds SQLite's open to the checked file is the folder: no run can write in it (both run
    gate layers protect it), so between the checks and the open only the owner's own processes can change a name,
    and SQLite notices a database file renamed or replaced under an open connection. The check after the open is a
    backstop: it catches a name pointed elsewhere and left there, not one pointed away and back. Anything that fails
    is :class:`Unavailable`.
    """
    import sqlite3

    from scout.kb.hook_paths import NOTE_INDEX_NAME

    name = _file_name(vault, db)
    folder, where = owner_folder.open_owner_folder(NOTE_INDEX_NAME)
    try:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(name, flags, 0o600, dir_fd=folder)
        try:
            held = os.fstat(fd)
            if not _own(held):
                raise Unavailable("not the index's own file")
            os.fchmod(fd, 0o600)  # one made by another umask is narrowed too
            _check_sides(folder, name)
            path = where / name
            con = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
            try:
                # The names may have been pointed elsewhere between the checks and SQLite's open.
                now = os.stat(path)
                if not owner_folder.same_folder(folder, where) or (now.st_dev, now.st_ino) != (
                    held.st_dev,
                    held.st_ino,
                ):
                    raise Unavailable("the index was replaced")
            except BaseException:
                con.close()
                raise
        finally:
            os.close(fd)
    finally:
        os.close(folder)
    try:
        con.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        # No WAL: its -wal and -shm are opened by name at every statement, past any check (review of #1031).
        con.execute("PRAGMA journal_mode = DELETE")
        if con.execute("PRAGMA user_version").fetchone()[0] != db.version:
            con.execute("BEGIN IMMEDIATE")
            # Another process may have rebuilt it while this one waited for the lock.
            if con.execute("PRAGMA user_version").fetchone()[0] != db.version:  # pragma: no branch
                names = con.execute(
                    "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'view') ORDER BY rowid"
                ).fetchall()
                for kind, name in names:
                    if not str(name).startswith("sqlite_"):
                        con.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
                for stmt in db.tables:
                    con.execute(stmt)
                con.execute(f"PRAGMA user_version = {db.version}")
            con.execute("COMMIT")
    except BaseException:
        con.close()
        raise
    return con


@contextlib.contextmanager
def _opened(vault: Path, db: Database) -> Iterator[sqlite3.Connection]:
    con = _connect(vault, db)
    try:
        yield con
    finally:
        with contextlib.suppress(Exception):
            if con.in_transaction:
                con.execute("ROLLBACK")
        con.close()


def in_a_run(env: Mapping[str, str] | None = None) -> bool:
    """Whether this process may be a scheduled run's, which never uses the index: its environment says a run or
    another reader (:func:`scout.kb.reader.is_scheduled`), or it runs in a sandbox. Then every call answers uncached
    before it walks for labels, rather than learning it from the kernel's refusal (the run profile denies the
    folder's reads and writes), and where there is no kernel sandbox (``SCOUT_RUN_SANDBOX=off``, Linux) a run's
    engine doesn't write the owner's index.

    Not the process-table half of :func:`scout.sandbox.broker.scheduled_caller`: it costs a ``ps`` on every call, a
    third of what the index saves. What gets past this is a run that scrubbed its environment with no sandbox on,
    which can rewrite the notes the index is derived from anyway."""
    from scout.kb.reader import is_scheduled
    from scout.sandbox import backend  # not the broker, whose module would cost each read more than the index saves

    return is_scheduled(os.environ if env is None else env) or backend.current().inside()


def _with_index(vault: Path, what: str, run: Any, db: Database = NOTES) -> Any:
    """``run(connection)``, or None when the index can't answer.

    A file SQLite reports damaged is deleted and rebuilt once. Anything else (busy, read-only,
    unwritable, a second failure, any other error) gives None, and the caller answers without the
    index: it is only ever a shortcut to the answer the uncached path gives.
    """
    import sqlite3

    if in_a_run():
        return None
    rebuilt = False
    while True:
        try:
            with timing.phase(what), _opened(vault, db) as con:
                return run(con)
        except sqlite3.DatabaseError as e:
            if rebuilt or not _corrupt(e) or not _remove(vault, db):
                return None
            rebuilt = True
        except Exception:
            return None


# ----- notes, keys and links -----------------------------------------------------------


def _parse(path: Path, rel: str) -> tuple[bool, set[str], set[str], list[tuple[int, str, str, int, str]]] | None:
    """``(linkable, keys, stem keys, links)`` of one note; None when it can't be read (no row is kept)."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:  # the export leaves such a file out: no node, no keys, no links
        return False, set(), set(), []
    text = raw.decode("utf-8", errors="replace")
    _props, names = frontmatter_head_info(text)
    links = [
        (i, link.target, norm_target(link.target), link.line, link.section)
        for i, link in enumerate(body_links(text))
        if link.target
    ]
    return True, path_keys_for_md(rel, names), stem_keys(rel), links


def _differ(con: sqlite3.Connection, want: Mapping[str, StatKey]) -> tuple[list[str], list[str]]:
    """``(changed, gone)``: notes whose stored stat key isn't ``want``'s, and stored notes not in it."""
    stored = {row[0]: tuple(row[1:]) for row in con.execute("SELECT path, mtime_ns, ctime_ns, size, ino FROM notes")}
    return [rel for rel, key in want.items() if stored.get(rel) != key], [rel for rel in stored if rel not in want]


def _refresh(con: sqlite3.Connection, vault: Path, stats: Mapping[str, os.stat_result]) -> int:
    """Bring the rows in line with ``stats`` (every markdown note the walk listed); the number re-read.

    Returns inside the transaction in which the rows were last compared with ``stats``, so the
    caller's query reads rows that match them: another process may commit rows from an older view
    of the vault at any moment outside it. With nothing to change that is a read transaction.
    Otherwise changed notes are parsed before the write lock is taken (so a writer holds it only
    to apply them and run the query), and compared again under it: a note another process wrote
    meanwhile is parsed under the lock.
    """
    want = {rel: stat_key(st) for rel, st in stats.items() if rel.endswith(".md")}
    con.execute("BEGIN")
    changed, gone = _differ(con, want)
    if not changed and not gone:
        return 0
    con.execute("COMMIT")
    parsed = {rel: _parse(vault / rel, rel) for rel in changed}
    con.execute("BEGIN IMMEDIATE")
    changed, gone = _differ(con, want)
    now = time.time_ns()
    for rel in [*gone, *changed]:
        con.execute("DELETE FROM notes WHERE path = ?", (rel,))
        con.execute("DELETE FROM keys WHERE path = ?", (rel,))
        con.execute("DELETE FROM links WHERE src = ?", (rel,))
    for rel in changed:
        result = parsed[rel] if rel in parsed else _parse(vault / rel, rel)
        if result is None:
            continue
        ok, keys, stems, links = result
        key = want[rel]
        row_key = key if now - key[0] > RACY_WINDOW_NS else _UNSETTLED
        con.execute("INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?)", (rel, *row_key, int(ok)))
        con.executemany("INSERT INTO keys VALUES (?, ?, ?)", [(k, rel, int(k in stems)) for k in keys])
        con.executemany("INSERT INTO links VALUES (?, ?, ?, ?, ?, ?)", [(rel, *link) for link in links])
    return len(changed)


def _in_chunks(con: sqlite3.Connection, sql: str, values: Sequence[str]) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for i in range(0, len(values), _CHUNK):
        chunk = values[i : i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        rows.extend(con.execute(sql.format(marks=marks), chunk).fetchall())
    return rows


def _backlinks(
    con: sqlite3.Connection,
    rel: str,
    labels: Mapping[str, Label],
    reader: str,
    policy: Policy,
) -> list[dict[str, Any]]:
    def sees(path: str) -> bool:
        label = labels.get(path)
        return label is not None and visible_to(label, reader, policy)

    row = con.execute("SELECT ok FROM notes WHERE path = ?", (rel,)).fetchone()
    if row is None or not row[0] or not sees(rel):
        return []
    own_keys = [k for (k,) in con.execute("SELECT key FROM keys WHERE path = ?", (rel,))]
    sql = "SELECT src, ord, target, norm, line, section FROM links WHERE {col} IN ({{marks}})"
    found = {(r[0], r[1]): r for col in ("target", "norm") for r in _in_chunks(con, sql.format(col=col), own_keys)}
    candidates = [found[k] for k in sorted(found)]
    asked = sorted({s for r in candidates for s in (r[2], r[3]) if s})
    owners: dict[str, str] = {}
    stems: dict[str, set[str]] = {}
    for key, path, stem in _in_chunks(con, "SELECT key, path, stem FROM keys WHERE key IN ({marks})", asked):
        if not sees(path):  # a hidden note answers to no link of this reader's
            continue
        if key not in owners or path < owners[key]:
            owners[key] = path
        if stem:
            stems.setdefault(key, set()).add(path)

    agg: dict[str, LinkAggregate] = {}
    for src, _ord, target, _norm, line, section in candidates:
        if not sees(src) or resolve_target(target, owners.get) != rel:
            continue
        ambiguous = is_ambiguous(target, lambda k: stems.get(k, set()))
        agg.setdefault(src, LinkAggregate()).add(line, section, ambiguous)
    return [{"source": src, **a.to_json(), "label": labels[src].to_json()} for src, a in sorted(agg.items())]


def backlinks(vault: Path, reader: str, rel: str) -> list[dict[str, Any]] | None:
    """``FilesBackend.backlinks`` rows for the note ``rel`` from the index; None when the index can't answer.

    ``vault`` is resolved and ``rel`` normalized by the caller, and ``reader`` reads something.
    The rows equal the uncached property-graph path's: the same notes are listed (by the same file
    walk, with the same labels), and links resolve by the same function against the same keys.
    """
    from scout.kb.read import all_labels, load_policy

    if in_a_run():
        return None  # before the label walk: the caller makes its own
    policy = load_policy(vault)
    stats: dict[str, os.stat_result] = {}
    labels = all_labels(vault, policy, stats=stats)
    if rel not in labels and ":" in rel:
        # A placeholder key of the export (``issueref:PROJ-1``, ``unresolved:x``): only the export knows those.
        return None

    def run(con: sqlite3.Connection) -> list[dict[str, Any]]:
        reread = _refresh(con, vault, stats)
        rows = _backlinks(con, rel, labels, reader, policy)
        con.execute("COMMIT")
        timing.note(note_index_reread=reread)
        return rows

    result: list[dict[str, Any]] | None = _with_index(vault, "note-index", run)
    return result


# ----- graph snapshots --------------------------------------------------------------


@functools.cache
def _engine_stamp() -> str:
    """The engine's own source files' stat keys, hashed: a checkout edited between releases (a
    dev-managed install) never reads a graph built by other code under the same version."""
    # os.scandir, not Path.rglob: each fresh process pays for this, and pathlib's objects cost most of it.
    root = str(Path(__file__).resolve().parents[1])
    keys: list[tuple[str, int, int]] = []
    folders = [""]
    while folders:
        folder = folders.pop()
        with contextlib.suppress(OSError), os.scandir(os.path.join(root, folder)) as entries:
            for entry in entries:
                rel = folder + entry.name
                with contextlib.suppress(OSError):
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name != "__pycache__":
                            folders.append(rel + "/")
                    elif entry.name.endswith(".py"):
                        st = entry.stat()
                        keys.append((rel, st.st_mtime_ns, st.st_size))
    keys.sort()
    return hashlib.sha256(json.dumps(keys, separators=(",", ":")).encode("utf-8")).hexdigest()


def _graph_fingerprint(
    vault: Path,
    given: Path,
    kb: str,
    schema: str,
    schema_bytes: bytes,
    policy: Policy,
    notes: Sequence[tuple[str, StatKey]],
) -> str:
    from scout.kb.read import policy_hash

    material = [
        GRAPH_FORMAT,
        __version__,
        _engine_stamp(),
        CLASSIFIER_VERSION,
        str(vault),
        str(given),
        kb,
        schema,
        hashlib.sha256(schema_bytes).hexdigest(),
        policy_hash(policy),
        notes,
    ]
    return hashlib.sha256(json.dumps(material, separators=(",", ":")).encode("utf-8")).hexdigest()


def _kb_notes(vault: Path, kb: str, policy: Policy) -> list[tuple[str, StatKey]] | None:
    """Each markdown note under the KB root as ``KnowledgeGraph.load`` walks it, with its stat key."""
    from scout.kb.file_walk import Scope, walk
    from scout.kb.privacy import normalize_rel

    kb_real = Path(kb).resolve()
    try:
        under = normalize_rel(vault, kb_real)
    except ValueError:
        return None
    return sorted((rel, stat_key(st)) for rel, st in walk(vault, Scope(policy), under, kb_real) if rel.endswith(".md"))


def _settled(notes: Sequence[tuple[str, StatKey]], schema_mtime_ns: int) -> bool:
    now = time.time_ns()
    return now - schema_mtime_ns > RACY_WINDOW_NS and all(now - key[0] > RACY_WINDOW_NS for _rel, key in notes)


def load_graph_snapshot(
    vault: Path, reader: str, given: Path, kb: str, schema: str, policy: Policy
) -> tuple[Any, Any, list[str] | None]:
    """``(graph or None, store, listing)`` for the owner: the stored graph when nothing it was built from changed.

    ``vault`` is resolved; ``given`` is the vault as the caller spelled it (the graph keeps it), and
    ``kb`` the KB root as the load is given it (entities' ``_source_path`` start with it).

    ``store`` is what :func:`save_graph_snapshot` needs to store the graph the caller then loads; None
    when it shouldn't be stored (another reader, a note still being written, an unusable index).
    ``listing`` is the KB's notes as this check walked them, for the load to use instead of walking
    again (``KnowledgeGraph(listing=...)``); None when it made no walk.
    """
    if reader != "owner" or in_a_run():
        return None, None, None
    notes = _kb_notes(vault, kb, policy)
    try:
        schema_mtime_ns = os.stat(schema).st_mtime_ns  # stat before read, as for notes
        schema_bytes = Path(schema).read_bytes()
    except OSError:
        return None, None, None  # the load reports it
    if notes is None:
        return None, None, None  # a KB root outside the vault: the load reports it
    listing = [rel for rel, _key in notes]
    fingerprint = _graph_fingerprint(vault, given, kb, schema, schema_bytes, policy, notes)

    settled = _settled(notes, schema_mtime_ns)

    def run(con: sqlite3.Connection) -> tuple[str | None, bool]:
        """``(stored graph, whether to store this load)``.

        A graph is stored only when the previous load saw the same inputs ("seen"): a vault edited
        between every call (a run writing notes) then never pays for encoding a graph no call reads.
        """
        con.execute("BEGIN")
        marks = dict(con.execute("SELECT name, fingerprint FROM graphs WHERE name IN ('full', 'seen')").fetchall())
        if marks.get("full") == fingerprint:
            data = con.execute("SELECT data FROM graphs WHERE name = 'full'").fetchone()[0]
            con.execute("COMMIT")
            return data, True
        con.execute("COMMIT")
        if marks.get("seen") == fingerprint:
            return None, True
        if settled:
            con.execute("INSERT OR REPLACE INTO graphs VALUES ('seen', ?, '')", (fingerprint,))
        return None, False

    data, again = _with_index(vault, "graph-snapshot", run) or (None, False)
    store = (fingerprint,) if settled and again else None
    if data is None:
        return None, store, listing
    try:
        graph = _restore(data, given, reader, kb, schema)
    except Exception:  # RecursionError and AttributeError included
        return None, store, listing  # written by a broken build: replaced once this load is stored
    timing.note(graph="snapshot")
    return graph, None, None


def _restore(data: str, vault: Path, reader: str, kb: str, schema: str) -> KnowledgeGraph:
    from scout.kb.ontology import KnowledgeGraph
    from scout.kb.read import _dec

    doc = json.loads(data)
    entities, parsed_schema = _dec(doc["entities"]), _dec(doc["schema"])
    if not isinstance(parsed_schema, dict):
        raise ValueError("malformed graph snapshot")
    graph = KnowledgeGraph(schema, kb, reader=reader, vault=vault, schema=parsed_schema)
    if not isinstance(entities, dict) or not isinstance(doc["relationships"], list):
        raise ValueError("malformed graph snapshot")
    graph.entities = entities
    graph.relationships = doc["relationships"]
    graph.notes = doc["notes"]
    graph.note_relationships = doc["note_relationships"]
    graph.parse_errors = doc["parse_errors"]
    graph.bad_relationships = doc["bad_relationships"]
    graph._build_indexes()
    return graph


def save_graph_snapshot(vault: Path, store: Any, graph: KnowledgeGraph) -> None:
    """Store ``graph`` (just loaded) under ``store``'s fingerprint; a graph with no exact JSON form isn't stored."""
    from scout.kb.read import MAX_ENCODED, _dec, _enc, _NotJSON

    if store is None:
        return
    (fingerprint,) = store
    try:
        for entity in graph.entities.values():
            _enc(entity, left=[MAX_ENCODED])  # one note at a time: a total would grow with the vault
        entities = _enc(graph.entities)
        parsed_schema = _enc(graph.schema)
        if _dec(entities) != graph.entities or _dec(parsed_schema) != graph.schema:
            return
        data = json.dumps(
            {
                "entities": entities,
                "relationships": graph.relationships,
                "notes": graph.notes,
                "note_relationships": graph.note_relationships,
                "parse_errors": graph.parse_errors,
                "bad_relationships": graph.bad_relationships,
                "schema": parsed_schema,  # its bytes are in the fingerprint
            },
            separators=(",", ":"),
        )
    except (_NotJSON, RecursionError, ValueError, TypeError, KeyError):
        return

    def run(con: sqlite3.Connection) -> None:
        con.execute("INSERT OR REPLACE INTO graphs VALUES ('full', ?, ?)", (fingerprint, data))

    _with_index(vault, "graph-snapshot", run)
