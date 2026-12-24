"""The lab's JSON read model: ``lab list``, ``lab show`` and ``lab uses``.

These documents are a contract with the macOS app (``tests/fixtures/contract/lab-list.json``,
``lab-thread.json`` and ``lab-uses.json``). Everything returned is plain JSON data: YAML dates become ISO strings and
no absolute path is emitted. Nothing here writes.

**What a reader who doesn't see everything gets.** Unless the reader is full (``owner``, ``autonomous``), a
thread is left out when its front page isn't in the reader's visibility map or says it is private, and so is an
experiment whose note exists but isn't labeled ``normal`` in that map (a private note, or one the reader may not
see). A left-out experiment is gone from every part of the document: ``lab show``'s ``experiments`` list (with its
``frontmatter``), the experiment-ID lists of ``lab list`` (whose ``due`` and ``held`` read the note), and the
replies and unanswered comments counted on its line. ``lab show`` counts them in ``private_experiments``, as
``lab.md`` counts private threads; it is 0 for a full reader. An experiment with no note is kept, with
``frontmatter`` null.

**Links** (:mod:`scout.lab.refs`): each feed item's ``refs`` and each Evidence row's ``title``, ``as_of`` and
``path`` name only notes the reader may see. A plain mention of a visible Evidence note comes back as ``[[name]]``
in ``understanding``, the standing, question notes, Evidence reasons and timeline bullets; nothing is written. A
full reader gets every Evidence row, with those three null when it resolves to no note. A reader who isn't full
gets only the rows that resolve to a visible note, since an unresolved name could be a private note's alias, and
``private_evidence`` counts the rest (0 for a full reader). Text already on the page is left as written, a hidden
note's name in it included.

``lab uses`` turns the Evidence rows round: under each note's path, the threads that list it. Only the threads ``lab
list`` would show the reader and the notes that reader may see are there, and nothing counts what was left out.

**Study notes follow the same rule.** A study note under ``knowledge-base/projects/*/research/`` (a finished study in
the feed, a running study or pre-registration in ``in_progress``) is left out for a reader whose map doesn't label it
``normal``, and so is the experiment note behind a feed item. ``lab show`` counts what it left out in
``private_results`` (0 for a full reader), and the "where it stands" count (``standing.results_since``) runs over
the items that reader can see, so it never gives away a private result. For the same reason the front page's
``standing_covers`` (a digest of every item, private ones included, that the standing was written over, never its
key) is withheld from ``lab show``'s ``frontmatter`` for a reader who isn't full: its length still counts them.
``lab list``'s ``latest`` is the first visible feed item, and its ``in_progress`` counts the visible running lines.

``lab list`` gives each thread ``checkpoint_bytes``: the bytes under the ``checkpoints/`` folders of the experiments
the reader may see (those folders are never committed). A left-out experiment's checkpoints don't count.

``lab list``'s ``experiments.running_detail`` has one entry per ``running`` EID, in the same order: ``detached``
(whether the owner's folder holds a detached run's record for it, :mod:`scout.lab.runs`), and for a detached one
``elapsed`` and ``deadline`` (both ``HhMm``, from its start) and ``finished`` (its supervisor recorded an outcome,
which ``lab experiment collect`` reads). For one that isn't detached they are null.

**Owner comments are verified** against the owner's record (:mod:`scout.lab.vouch`). Every comment and reply carries
``verified``: true or false for an author other than ``scout``, null for Scout's own. Only verified comments are owner
steering: ``unanswered_comments`` counts those alone. The others are plain text, listed apart so the owner can post
them again or delete them: ``lab show``'s ``unverified_comments`` (``target``, ``author``, ``stamp``, ``line``), and
``lab list``'s per-thread count and ``needs_you.unverified_comments``. An experiment's ``held`` still counts every
unanswered owner-attributed comment: a hold only stops work (fail closed). None of these are counted on a left-out
experiment's line.

``lab list``'s ``switches`` are the owner's Lab switches a run plans by (:func:`switches`), all off by default:
``experiments`` (the run broker runs scripts), ``detached`` (``lab.detached_max_hours`` and ``lab.max_detached``
both set), ``weights`` (``lab.weights_max_bytes`` set) and ``gpu``. A run reads them in its session context's lab
block, so it never plans what it can't run (review of #831).
"""

from __future__ import annotations

import datetime as _dt
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scout import config
from scout.errors import LabError
from scout.lab import experiments, feed, ops, paths, studies, vouch
from scout.lab.model import (
    CLOSE_PREFIX,
    THREAD_STATUSES,
    Comment,
    EvidenceRef,
    ExperimentRef,
    Problem,
    Question,
    Thread,
    TimelineEntry,
)
from scout.lab.parser import load_thread, parse_experiment, parse_timeline
from scout.lab.refs import Notes, link_plain_names
from scout.lab.studies import StudyNote

SCHEMA_VERSION = 1
TIMELINE_LIMIT = 50
_RAISED_RE = re.compile(r"^raised (\d{4}-\d\d-\d\d)(?: by .*)?$")
_CLOSE_PREFIX = CLOSE_PREFIX


def _json(value: Any) -> Any:
    """``value`` with dates and datetimes as ISO strings, recursively; anything else odd as ``str``."""
    if isinstance(value, _dt.datetime | _dt.date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_json(v) for v in value]
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def _moment(vault: Path, now: _dt.datetime | None) -> _dt.datetime:
    return now if now is not None else config.now(vault)


def _rel(vault: Path, path: Path) -> str:
    return path.relative_to(vault).as_posix()


# --- list ------------------------------------------------------------------------------


def _questions(thread: Thread) -> list[Question]:
    return [*thread.open, *thread.answered]


def _raised_recently(thread: Thread, now: _dt.datetime) -> int:
    today = now.date()
    start = today - _dt.timedelta(days=7)
    count = 0
    for q in _questions(thread):
        m = _RAISED_RE.match(q.when)
        if not m:
            continue
        try:
            day = _dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if start <= day <= today:
            count += 1
    return count


def _scout_replies(thread: Thread, hidden: set[str]) -> list[dict[str, str]]:
    """Every Scout reply anywhere in the thread as ``{target, stamp}``, newest first; none on a ``hidden``
    experiment's line."""
    found: list[tuple[str, str]] = []
    holders: list[tuple[str, list[Comment]]] = [(q.qid, q.comments) for q in _questions(thread)]
    holders += [(e.eid, e.comments) for e in thread.experiments if e.eid not in hidden]
    holders.append(("thread", thread.comments))
    for target, comments in holders:
        for c in comments:
            found.extend((target, r.stamp or "") for r in c.replies if r.is_scout)
    found.sort(key=lambda pair: pair[1], reverse=True)
    return [{"target": target, "stamp": stamp} for target, stamp in found]


def _proposes_close(thread: Thread) -> bool:
    """Whether Scout's close proposal still waits on the owner: the last top-level Scout thread comment starts
    with the close prefix, no verified owner thread comment comes after it, and nobody but Scout replied to it with
    a verified comment. The owner clears it by closing the thread or by commenting to keep it going; a forged
    "owner" line (unverified: :mod:`scout.lab.vouch`) clears nothing. Call :func:`scout.lab.vouch.annotate` first."""
    index = next((i for i in range(len(thread.comments) - 1, -1, -1) if thread.comments[i].is_scout), None)
    if index is None:
        return False
    last = thread.comments[index]
    if not last.text.startswith(_CLOSE_PREFIX):
        return False
    if any(not c.is_scout and c.verified is True for c in thread.comments[index + 1 :]):
        return False
    return all(r.is_scout or r.verified is not True for r in last.replies)


def _hidden_experiments(vault: Path, thread: Thread, labels: Mapping[str, str] | None, full: bool) -> set[str]:
    """The IDs of the experiments a reader who isn't ``full`` may not see: their note exists and isn't labeled
    ``normal`` in ``labels``, the reader's visibility map (a path missing from it is private)."""
    if full:
        return set()
    seen = labels or {}
    hidden: set[str] = set()
    for e in thread.experiments:
        note = paths.experiment_note(vault, thread.slug, e.eid)
        if note is not None and seen.get(_rel(vault, note)) != "normal":
            hidden.add(e.eid)
    return hidden


def _unanswered(thread: Thread, hidden: set[str]) -> int:
    """The verified owner comments with no Scout reply (call :func:`scout.lab.vouch.annotate` first)."""
    return sum(1 for target, _ in thread.unanswered_owner_comments(verified_only=True) if target not in hidden)


def _unverified(thread: Thread, hidden: set[str]) -> list[dict[str, Any]]:
    """The owner-attributed comments and replies the owner's record doesn't vouch for, none on a hidden line."""
    return [
        {"target": target, "author": c.author, "stamp": c.stamp, "line": c.line}
        for target, c in thread.unverified_owner_comments()
        if target not in hidden
    ]


def _running_detail(
    vault: Path, slug: str, eids: list[str], now: _dt.datetime, env: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Each running experiment's detached run, if any (the module docstring). Reads the owner's records only."""
    from scout.lab import runs

    out: list[dict[str, Any]] = []
    for eid in eids:
        try:
            record = runs.read(runs.record_path(vault, slug, eid, env))
        except LabError:
            record = None
        started = None if record is None else runs.parse_time(record.started)
        deadline = None if record is None else runs.parse_time(record.deadline)
        if record is None or started is None or deadline is None:
            out.append({"eid": eid, "detached": False, "elapsed": None, "deadline": None, "finished": None})
            continue
        finished = runs.parse_time(str((record.outcome or {}).get("finished") or "")) if record.outcome else None
        end = finished if finished is not None else now
        out.append(
            {
                "eid": eid,
                "detached": True,
                "elapsed": runs.hhmm((end - started).total_seconds()),
                "deadline": runs.hhmm((deadline - started).total_seconds()),
                "finished": record.outcome is not None,
            }
        )
    return out


def _experiment_ids(vault: Path, thread: Thread, now: _dt.datetime, hidden: set[str]) -> dict[str, list[str]]:
    """``planned``, ``running``, ``due`` and ``held``: the due experiments that the owner has a comment waiting
    on, on the experiment's line or on any question it lists. Scout answers those before it runs them. The
    ``hidden`` experiments are left out."""
    waiting = {target for target, _ in thread.unanswered_owner_comments()}
    planned = [e.eid for e in thread.experiments if e.status == "planned" and e.eid not in hidden]
    running = [e.eid for e in thread.experiments if e.status == "running" and e.eid not in hidden]
    due: list[str] = []
    held: list[str] = []
    for eid in planned:
        note = paths.experiment_note(vault, thread.slug, eid)
        if note is None:
            continue
        try:
            exp = parse_experiment(thread.slug, note.read_text(encoding="utf-8"))
            not_before = experiments.as_datetime(exp.frontmatter.get("not_before"), now.tzinfo, "not_before")
        except (OSError, UnicodeDecodeError, LabError):
            continue
        if not_before <= now:
            due.append(eid)
            if eid in waiting or waiting.intersection(exp.questions):
                held.append(eid)
    return {"planned": planned, "running": running, "due": due, "held": held}


def _checkpoint_bytes(vault: Path, thread: Thread, hidden: set[str]) -> int:
    """The bytes of the regular files under the ``checkpoints/`` folder of each of the thread's experiments the
    reader may see (``hidden`` ones are left out, like everywhere else), each inode once and no link followed or
    counted. Those folders are never committed, so the wrap can say what they hold."""
    total = 0
    seen: set[tuple[int, int]] = set()
    stack: list[Path] = []
    for e in thread.experiments:
        note = None if e.eid in hidden else paths.experiment_note(vault, thread.slug, e.eid)
        if note is not None:
            stack.append(paths.experiment_dir(note) / "checkpoints")
    while stack:
        folder = stack.pop()
        try:
            if folder.is_symlink():
                continue
            with os.scandir(folder) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        if (st.st_dev, st.st_ino) not in seen:
                            seen.add((st.st_dev, st.st_ino))
                            total += st.st_size
        except OSError:
            continue
    return total


def _visible(labels: Mapping[str, str] | None, full: bool) -> Callable[[str], bool]:
    """Whether the reader may see a note: always for a full reader, else only when ``labels`` says ``normal``."""
    if full:
        return lambda rel: True
    seen = labels or {}
    return lambda rel: seen.get(rel) == "normal"


def _timeline_entries(vault: Path, slug: str) -> list[TimelineEntry]:
    try:
        return parse_timeline(paths.timeline_path(vault, slug).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []


def _summary(
    vault: Path,
    thread: Thread,
    now: _dt.datetime,
    hidden: set[str],
    env: Mapping[str, str] | None = None,
    *,
    notes: list[StudyNote],
    visible: Callable[[str], bool],
) -> dict[str, Any]:
    questions = _questions(thread)
    built = feed.build(vault, thread, _timeline_entries(vault, thread.slug), notes, visible)
    where = feed.standing(thread, built.items)
    latest = built.items[0] if built.items else None
    last_run = thread.frontmatter.get("last_run")
    ids: dict[str, Any] = dict(_experiment_ids(vault, thread, now, hidden))
    ids["running_detail"] = _running_detail(vault, thread.slug, ids["running"], now, os.environ if env is None else env)
    return {
        "slug": thread.slug,
        "path": _rel(vault, paths.front_page(vault, thread.slug)),
        "title": thread.title,
        "question": thread.question,
        "status": thread.status,
        "visibility": thread.visibility,
        "counts": {
            "open": sum(1 for q in thread.open if q.status == "open"),
            "answered": sum(1 for q in questions if q.status == "answered"),
            "dropped": sum(1 for q in questions if q.status == "dropped"),
            "raised_7d": _raised_recently(thread, now),
        },
        "unanswered_comments": _unanswered(thread, hidden),
        "unverified_comments": len(_unverified(thread, hidden)),
        "scout_replies": _scout_replies(thread, hidden),
        "proposes_close": _proposes_close(thread),
        "experiments": ids,
        "last_run": None if last_run is None else _json(last_run),
        "problems": len(thread.problems),
        "checkpoint_bytes": _checkpoint_bytes(vault, thread, hidden),
        "latest": (
            None
            if latest is None
            else {
                "kind": latest.kind,
                "id": latest.id,
                "headline": latest.headline,
                "verdict": latest.verdict,
                "date": latest.date,
            }
        ),
        "in_progress": len(built.in_progress),
        "standing_as_of": None if where is None else where["as_of"],
        "results_since_standing": None if where is None else where["results_since"],
    }


def _broken_summary(vault: Path, thread: Thread, exc: Exception, hidden: set[str]) -> dict[str, Any]:
    """The row for a thread whose summary couldn't be built: the same keys, nothing counted, the failure named
    in ``error`` and counted as one more problem, so the app shows it as not matching the lab format."""
    return {
        "slug": thread.slug,
        "path": _rel(vault, paths.front_page(vault, thread.slug)),
        "title": str(thread.title),
        "question": str(thread.question),
        "status": thread.status,
        "visibility": thread.visibility,
        "counts": {"open": 0, "answered": 0, "dropped": 0, "raised_7d": 0},
        "unanswered_comments": 0,
        "unverified_comments": 0,
        "scout_replies": [],
        "proposes_close": False,
        "experiments": {"planned": [], "running": [], "due": [], "held": [], "running_detail": []},
        "last_run": None,
        "problems": len(thread.problems) + 1,
        "checkpoint_bytes": _checkpoint_bytes(vault, thread, hidden),
        "latest": None,
        "in_progress": 0,
        "standing_as_of": None,
        "results_since_standing": None,
        "error": f"cannot summarize this thread: {exc.__class__.__name__}: {exc}"[:300],
    }


def _status_rank(status: str) -> int:
    return THREAD_STATUSES.index(status) if status in THREAD_STATUSES else len(THREAD_STATUSES)


def _readable_threads(vault: Path, labels: Mapping[str, str] | None, full: bool) -> list[Thread]:
    """The threads the reader may see, by slug: unless ``full``, not one whose front page isn't in ``labels`` or
    whose own frontmatter says ``visibility: private``."""
    threads = ops._threads(vault)
    if full:
        return threads
    seen = labels or {}
    return [t for t in threads if _rel(vault, paths.front_page(vault, t.slug)) in seen and t.visibility != "private"]


def lab_list(
    vault: Path,
    labels: Mapping[str, str] | None,
    *,
    full: bool,
    now: _dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Every readable thread as a summary row, plus what needs the owner.

    ``labels`` is the reader's visibility map. Unless ``full``, a thread is left out when its front
    page is not in ``labels`` or its own frontmatter says ``visibility: private``, and an experiment when its
    note isn't labeled ``normal`` there (the module docstring). ``env``'s HOME finds the owner's detached-run
    records (default this process's environment).
    """
    moment = _moment(vault, now)
    vouches = vouch.load()
    notes = studies.scan(vault)  # one scan of the research folders per call
    visible = _visible(labels, full)
    rows: list[tuple[Thread, dict[str, Any]]] = []
    for thread in _readable_threads(vault, labels, full):
        vouch.annotate(thread, vouches)
        try:
            hidden = _hidden_experiments(vault, thread, labels, full)
            row = _summary(vault, thread, moment, hidden, env, notes=notes, visible=visible)
        except Exception as exc:  # noqa: BLE001 - one malformed thread must not empty the whole list
            # A failed summary can't say which experiments the reader may see: a partial reader sees none of them.
            row = _broken_summary(vault, thread, exc, set() if full else {e.eid for e in thread.experiments})
        rows.append((thread, row))
    rows.sort(key=lambda pair: (_status_rank(pair[0].status), pair[0].title.lower(), pair[0].slug))
    return {
        "schema_version": SCHEMA_VERSION,
        "threads": [row for _, row in rows],
        "switches": switches(env),
        "needs_you": {
            "proposals": sum(1 for t, _ in rows if t.status == "proposed"),
            # Only a thread the owner can still close waits on them: a closed or rejected thread keeps
            # Scout's last close comment, and counting it would never clear the app's badge.
            "close_proposals": sum(1 for t, _ in rows if t.status in ("active", "paused") and _proposes_close(t)),
            "unverified_comments": sum(int(row["unverified_comments"]) for _, row in rows),
        },
    }


def switches(env: Mapping[str, str] | None = None) -> dict[str, bool]:
    """The owner's Lab switches (``config.json``'s ``"lab"`` block, :func:`scout.sandbox.broker.load_lab_limits`),
    with ``env``'s HOME (default this process's environment). Each is off until the owner sets it; a missing or
    unreadable config reads as all off."""
    from scout.sandbox.broker import load_lab_limits

    limits = load_lab_limits(os.environ if env is None else env)
    return {
        "experiments": limits.experiments_enabled,
        "detached": limits.detached_max_hours > 0 and limits.max_detached > 0,
        "weights": limits.weights_max_bytes > 0,
        "gpu": limits.gpu,
    }


# --- uses ------------------------------------------------------------------------------


def lab_uses(vault: Path, labels: Mapping[str, str] | None = None, *, full: bool = True) -> dict[str, Any]:
    """Which threads rest on each note: ``notes`` maps a note's path to the threads whose Evidence names it, by
    title. ``labels`` and ``full`` are as for :func:`lab_list`. A name that resolves to no note the reader may see
    adds nothing."""
    links = Notes(vault, _visible(labels, full))
    used: dict[str, list[dict[str, str]]] = {}
    for thread in sorted(_readable_threads(vault, labels, full), key=lambda t: (t.title.lower(), t.slug)):
        refs = (links.ref(e.target) for e in thread.evidence)
        for path in {ref.path for ref in refs if ref is not None}:
            used.setdefault(path, []).append({"slug": thread.slug, "title": thread.title})
    return {"schema_version": SCHEMA_VERSION, "notes": {path: used[path] for path in sorted(used)}}


# --- show ------------------------------------------------------------------------------


def _comment(c: Comment) -> dict[str, Any]:
    return {
        "author": c.author,
        "text": c.text,
        "stamp": c.stamp,
        "line": c.line,
        "verified": c.verified,
        "replies": [_comment(r) for r in c.replies],
    }


def _question(q: Question, names: Mapping[str, str]) -> dict[str, Any]:
    return {
        "qid": q.qid,
        "text": q.text,
        "status": q.status,
        "when": q.when,
        "note": None if q.note is None else link_plain_names(q.note, names),
        "line": q.line,
        "comments": [_comment(c) for c in q.comments],
    }


def _experiment(vault: Path, slug: str, e: ExperimentRef) -> dict[str, Any]:
    frontmatter: dict[str, Any] | None = None
    note = paths.experiment_note(vault, slug, e.eid)
    if note is not None:
        try:
            frontmatter = _json(parse_experiment(slug, note.read_text(encoding="utf-8")).frontmatter)
        except (OSError, UnicodeDecodeError):
            frontmatter = None
    return {
        "eid": e.eid,
        "target": e.target,
        "title": e.title,
        "status": e.status,
        "when": e.when,
        "note": e.note,
        "line": e.line,
        "comments": [_comment(c) for c in e.comments],
        "frontmatter": frontmatter,
    }


def _evidence(e: EvidenceRef, links: Notes, names: Mapping[str, str], full: bool) -> dict[str, Any] | None:
    """One Evidence row, or None when a reader who isn't ``full`` may not be given it: it names no note that
    reader may see."""
    ref = links.ref(e.target)
    if ref is None and not full:
        return None
    return {
        "target": e.target,
        "why": link_plain_names(e.why, names),
        "line": e.line,
        "title": None if ref is None else ref.title,
        "as_of": None if ref is None else links.as_of(ref.path),
        "path": None if ref is None else ref.path,
    }


def _problem(p: Problem) -> dict[str, Any]:
    return {"line": p.line, "message": p.message}


def _reader_frontmatter(thread: Thread, full: bool) -> Any:
    """The page's frontmatter as JSON. ``standing_covers`` counts private study notes (and on a page #913 wrote,
    names them by key), so only a full reader sees it."""
    fm = _json(thread.frontmatter)
    if not full and isinstance(fm, dict):
        fm.pop("standing_covers", None)
    return fm


def lab_thread(
    vault: Path,
    slug: str,
    *,
    labels: Mapping[str, str] | None = None,
    full: bool = True,
    now: _dt.datetime | None = None,
) -> dict[str, Any]:
    """Everything the front page and timeline hold for one thread, as JSON. Raises ``LabError`` for an unknown slug.

    ``labels`` is the reader's visibility map and ``full`` whether the reader sees everything. Unless ``full``,
    the experiments whose note isn't labeled ``normal`` in ``labels`` are left out and counted in
    ``private_experiments``, and Evidence rows likewise in ``private_evidence`` (the module docstring). Whether
    the reader may see the thread itself is the caller's check (``lab show``)."""
    del now  # accepted for symmetry with lab_list; nothing in this document is relative to the clock
    paths.check_slug(slug)
    thread = vouch.annotate(load_thread(vault, slug))
    hidden = _hidden_experiments(vault, thread, labels, full)
    entries = _timeline_entries(vault, slug)
    visible = _visible(labels, full)
    links = Notes(vault, visible)
    built = feed.build(vault, thread, entries, studies.scan(vault), visible, links)
    names = built.names

    def linked(text: str) -> str:
        return link_plain_names(text, names)

    where = feed.standing(thread, built.items)
    if where is not None:
        where["text"] = linked(where["text"])
    evidence = [row for e in thread.evidence if (row := _evidence(e, links, names, full)) is not None]
    return {
        "schema_version": SCHEMA_VERSION,
        "slug": thread.slug,
        "path": _rel(vault, paths.front_page(vault, slug)),
        "title": thread.title,
        "status": thread.status,
        "visibility": thread.visibility,
        "frontmatter": _reader_frontmatter(thread, full),
        "question": thread.question,
        "understanding": linked(thread.understanding),
        "standing": where,
        "feed": [item.as_json() for item in built.items[: feed.FEED_LIMIT]],
        "in_progress": [item.as_json() for item in built.in_progress],
        "private_results": built.private,
        "open": [_question(q, names) for q in thread.open],
        "answered": [_question(q, names) for q in thread.answered],
        "experiments": [_experiment(vault, slug, e) for e in thread.experiments if e.eid not in hidden],
        "private_experiments": len(hidden),
        "evidence": evidence,
        "private_evidence": len(thread.evidence) - len(evidence),
        "comments": [_comment(c) for c in thread.comments],
        "unanswered_comments": _unanswered(thread, hidden),
        "unverified_comments": _unverified(thread, hidden),
        "timeline": [
            {"stamp": t.stamp, "tag": t.tag, "bullets": [linked(b) for b in t.bullets]}
            for t in entries[:TIMELINE_LIMIT]
        ],
        "problems": [_problem(p) for p in thread.problems],
    }
