"""The one-time move of a vault from the research queue onto the Lab, run by ``scout-update``.

Deterministic, and never calls a model: it lists what the old system left (open queue items and the topic notes
research runs wrote), records it under ``## Before the lab`` in ``lab.md`` and in a marker,
``.scout-state/lab-migration.json``. The marker makes the step run once: with it present, nothing is read or
written again, whatever appears in the queue later. A vault with nothing to move is marked ``done`` and gets no
``knowledge-base/lab/`` folder. Grouping past research into proposals is a research run's job, not this one.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal, get_args

from scout import plural
from scout.errors import LabError
from scout.kb.git_io import git_bytes
from scout.kb.privacy import classify, load_policy, own_visibility, read_head
from scout.kb.structure import split_page
from scout.lab import ops, paths
from scout.lab.model import Thread
from scout.safe_write import atomic_write_text

MARKER = ".scout-state/lab-migration.json"
MAX_MIGRATION_PROPOSALS = 8
# The open queue items "Before the lab" names (ruling: 40 keeps lab.md to about a screen; 300 items made 8.5 KB).
# The rest are counted in one line; the queue folder keeps them all.
MAX_LISTED_QUEUE_ITEMS = 40

QUEUE_DIR = "knowledge-base/research-queue"
QUEUE_FILE = "knowledge-base/research-queue.md"
# A topic note: in a space (layout v2) or in the one topics folder (layout v1), as the history names it.
TOPICS_RE = re.compile(r"^knowledge-base/(?:[^/]+/)?topics/")
OPEN_STATUSES = ("open", "in-progress", "in_progress", "")
# A research run's commit subject: ``research [HH:MM]: …``, or the older ``research: …``.
RESEARCH_SUBJECT_RE = re.compile(r"^research(?: \[[^\]]*\])?:")
OPENING = (
    "Research before the Lab lived in the research queue, in knowledge-base/research-queue/. "
    "Those files stay as history; runs no longer read them."
)

State = Literal["grouping-pending", "done"]


@dataclass(frozen=True)
class MigrationState:
    state: State
    started: str
    finished: str | None
    proposals: list[str]
    queue_items: list[str]


@dataclass(frozen=True)
class QueueItem:
    path: str
    title: str
    status: str
    visibility: str


# --- marker ----------------------------------------------------------------------------


def _marker(vault: Path) -> Path:
    return vault / MARKER


def _corrupt(why: str) -> LabError:
    return LabError(f"{MARKER} is corrupt ({why}); fix it or delete it and run scout-update again")


def _strings(raw: dict[str, Any], key: str) -> list[str]:
    value = raw[key]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _corrupt(f"'{key}' is not a list of strings")
    return list(value)


def read_state(vault: Path) -> MigrationState | None:
    """The marker, or None when there is none. A marker that doesn't read as one raises ``LabError``."""
    try:
        text = _marker(vault).read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise _corrupt(f"unreadable: {exc}") from None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _corrupt(f"not JSON: {exc}") from None
    if not isinstance(raw, dict):
        raise _corrupt("not a JSON object")
    missing = [k for k in ("state", "started", "finished", "proposals", "queue_items") if k not in raw]
    if missing:
        raise _corrupt(f"missing {', '.join(missing)}")
    if raw["state"] not in get_args(State):
        raise _corrupt(f"unknown state {raw['state']!r}")
    if not isinstance(raw["started"], str):
        raise _corrupt("'started' is not a string")
    if raw["finished"] is not None and not isinstance(raw["finished"], str):
        raise _corrupt("'finished' is neither a string nor null")
    return MigrationState(
        state=raw["state"],
        started=raw["started"],
        finished=raw["finished"],
        proposals=_strings(raw, "proposals"),
        queue_items=_strings(raw, "queue_items"),
    )


def _write_state_unlocked(vault: Path, state: MigrationState) -> None:
    """:func:`write_state` for a caller that already holds ``ops.lab_lock`` (it is not re-entrant)."""
    path = _marker(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(asdict(state), indent=2) + "\n")


def write_state(vault: Path, state: MigrationState) -> None:
    """Write the marker atomically, under the lab lock."""
    with ops.lab_lock(vault):
        _write_state_unlocked(vault, state)


# --- what the old system left ------------------------------------------------------------


def _title(fm: dict[str, Any], body: str, stem: str) -> str:
    raw = fm.get("title")
    title = " ".join(str(raw).split()) if raw is not None else ""
    if title:
        return title
    for line in body.splitlines():
        if line.startswith("# "):
            heading = " ".join(line[2:].split())
            if heading:
                return heading
    return stem


def open_queue_items(vault: Path) -> list[QueueItem]:
    """The ``knowledge-base/research-queue/*.md`` items still open or in progress (or with no status), by path."""
    folder = vault / QUEUE_DIR
    if not folder.is_dir():
        return []
    items: list[QueueItem] = []
    for entry in sorted(folder.glob("*.md")):
        if not entry.is_file():
            continue
        try:
            text = entry.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
        fm, body = split_page(text)
        raw_status = fm.get("status")
        status = "" if raw_status is None else str(raw_status).strip().lower()
        if status not in OPEN_STATUSES:
            continue
        rel = entry.relative_to(vault).as_posix()
        items.append(QueueItem(rel, _title(fm, body, entry.stem), status, own_visibility(text)))
    return items


def _is_index_page(rel: str) -> bool:
    """A folder's main page (``topics/topics.md``, ``topics/ml/ml.md``): an index, not research."""
    path = Path(rel)
    return path.stem == path.parent.name


def _git_error(proc: subprocess.CompletedProcess[bytes], what: str) -> LabError:
    detail = proc.stderr.decode("utf-8", errors="replace").strip() or f"exit {proc.returncode}"
    return LabError(f"cannot read the vault's git history ({what}): {detail}; the lab migration will retry next update")


def _research_topic_note_times(vault: Path) -> dict[str, int]:
    """Each of :func:`research_topic_notes`, with the commit time (Unix seconds) of the latest research-run commit
    that touched it; newest first (a tie keeps ``git log``'s order)."""
    if not (vault / ".git").exists():
        return {}
    head = git_bytes(vault, "rev-parse", "--verify", "-q", "HEAD")
    if head.returncode != 0:
        if head.returncode == 1 and not head.stderr.strip():
            return {}  # a repository with no commits yet
        raise _git_error(head, "git rev-parse HEAD")
    # Bytes, decoded leniently: an old commit message that isn't UTF-8 must not fail the upgrade.
    proc = git_bytes(vault, "log", "--format=%x00%ct%x00%s", "--name-only")
    if proc.returncode != 0:
        raise _git_error(proc, "git log")
    latest: dict[str, int] = {}  # in the order git log first names each note
    when: int | None = None  # the current commit's time, when it is a research run's
    for line in proc.stdout.decode("utf-8", errors="replace").split("\n"):
        if "\0" in line:
            _, stamp, subject = line.split("\0", 2)
            when = int(stamp) if RESEARCH_SUBJECT_RE.match(subject) else None
        elif (
            when is not None
            and TOPICS_RE.match(line)
            and line.endswith(".md")
            and not _is_index_page(line)
            and when > latest.get(line, -1)
        ):
            latest[line] = when
    rank = {rel: n for n, rel in enumerate(latest)}
    live = [rel for rel in latest if (vault / rel).is_file()]
    return {rel: latest[rel] for rel in sorted(live, key=lambda rel: (-latest[rel], rank[rel]))}


def research_topic_notes(vault: Path) -> list[str]:
    """Topic notes (``knowledge-base/topics/**.md``, or a space's ``topics/`` on layout v2) still in the tree that
    some research run's commit touched, sorted.

    Folder-index pages are left out. Empty when the vault is not a git repository of its own or has no commits
    yet. Any other git failure raises ``LabError``: "couldn't read the history" must never pass for "no history",
    or :func:`migrate` would mark the vault ``done`` and those notes would never be offered.
    """
    return sorted(_research_topic_note_times(vault))


# --- the step --------------------------------------------------------------------------


def _had_a_queue(vault: Path) -> bool:
    """The vault has the queue folder or the older single-file queue. No release since the Lab seeds either, so
    with neither the vault never had a queue, and the topic notes Lab-era research runs write are no backlog."""
    return (vault / QUEUE_DIR).exists() or (vault / QUEUE_FILE).exists()


def _migrated_on_another_clone(vault: Path) -> bool:
    """``lab.md`` as committed at HEAD already has a ``## Before the lab`` section.

    Read from HEAD, not the working tree: a section this clone wrote and never committed is a step cut short here.
    No repository, no commits or no committed ``lab.md`` is False, and the step runs (its git reads raise on a real
    failure).
    """
    if not (vault / ".git").exists():
        return False
    rel = paths.index_path(vault).relative_to(vault).as_posix()
    proc = git_bytes(vault, "show", f"HEAD:{rel}")
    if proc.returncode != 0:
        return False
    return bool(ops._before_the_lab(proc.stdout.decode("utf-8", errors="replace")))


def _literal(title: str) -> str:
    """``title`` with its square brackets escaped (``\\[``), so a ``[[`` in it cannot become a wikilink.

    Obsidian shows a backslash-escaped bracket as the bracket; the link scanners see no ``[[`` or ``]]`` pair.
    """
    return title.replace("[", "\\[").replace("]", "\\]")


def before_the_lab_body(items: list[QueueItem]) -> str:
    """The ``## Before the lab`` text: private items are counted, never named; at most ``MAX_LISTED_QUEUE_ITEMS``
    others are listed (the first by path), the rest counted."""
    lines = [OPENING, "", "Open when the Lab started:"]
    hidden = sum(1 for item in items if item.visibility == "private")
    visible = [item for item in items if item.visibility != "private"]
    lines.extend(f"- [[{Path(item.path).stem}]] — {_literal(item.title)}" for item in visible[:MAX_LISTED_QUEUE_ITEMS])
    if len(visible) > MAX_LISTED_QUEUE_ITEMS:
        more = len(visible) - MAX_LISTED_QUEUE_ITEMS
        lines.append(f"- …and {plural.count(more, 'more open item')} (see `{QUEUE_DIR}/`).")
    if hidden:
        lines.append(f"- {plural.count(hidden, 'private item')}, not listed.")
    if not items:
        lines.append("No open items.")
    return "\n".join(lines) + "\n"


def migrate(vault: Path, *, now: _dt.datetime | None = None) -> dict[str, Any]:
    """Move ``vault`` onto the Lab once; with a marker present, read and write nothing.

    A vault with neither queue path never had a queue: it is marked ``done`` without reading its history. The
    marker is host state (gitignored), so another clone of a migrated vault has none: a ``## Before the lab``
    section already committed in ``lab.md`` means the vault moved elsewhere, and the marker is written ``done`` with
    ``lab.md`` untouched. "Before the lab" is written before the marker, so a step cut short between the two (the
    section not yet committed) runs again in full. A queue item is counted as private, never named, when its own text
    or the privacy policy says so (as ``sources`` reads it). A git failure raises before anything is written, so the
    next update retries.
    """
    state = read_state(vault)
    if state is not None:
        return {"migrated": False, "state": state.state}
    when = ops.stamp(vault, now).replace(" ", "T")
    if not _had_a_queue(vault) or _migrated_on_another_clone(vault):
        write_state(vault, MigrationState("done", when, when, [], []))
        return {"migrated": False, "state": "done"}
    items, notes = _all_sources(vault)
    if not items and not notes:
        write_state(vault, MigrationState("done", when, when, [], []))
        return {"migrated": False, "state": "done"}
    ops.set_before_the_lab(vault, before_the_lab_body(items))
    write_state(vault, MigrationState("grouping-pending", when, None, [], [item.path for item in items]))
    return {"migrated": True, "open_items": len(items), "topic_notes": len(notes)}


# --- the grouping run ------------------------------------------------------------------

SOURCES_SCHEMA_VERSION = 1
# The most topic notes one grouping run is handed (ruling R9): a long history must not eat the run's budget.
SOURCE_NOTE_LIMIT = 60


def link_stem(target: str) -> str:
    """The file stem a wikilink target names, casefolded as the KB resolver matches it: ``ml/drift``,
    ``Drift.MD`` and ``drift#Intro`` all name ``drift``."""
    name = target.split("#", 1)[0].strip().rsplit("/", 1)[-1]
    if name.lower().endswith(".md"):
        name = name[:-3]
    return name.casefold()


def _stem(rel: str) -> str:
    """A source file's stem, casefolded to compare with :func:`link_stem`."""
    return Path(rel).stem.casefold()


def _classified(vault: Path, rels: list[str]) -> dict[str, str]:
    """``{path: visibility}`` as the privacy policy labels each file (path defaults and frontmatter both count)."""
    policy = load_policy(vault)
    out: dict[str, str] = {}
    for rel in rels:
        text, unreadable = read_head(vault / rel)
        out[rel] = classify(rel, text, policy, unreadable=unreadable).visibility
    return out


def _evidence_stems(vault: Path, visible: Callable[[Thread], bool]) -> set[str]:
    """The stems the Evidence of the threads ``visible`` keeps link to."""
    return {link_stem(e.target) for t in ops._threads(vault) if visible(t) for e in t.evidence}


def _all_sources(vault: Path) -> tuple[list[QueueItem], dict[str, str]]:
    """Every open queue item and every research topic note that isn't an index page, each with its visibility.

    A queue item is private when its own text or the policy says so. The notes come newest first (by the latest
    research-run commit that touched each).
    """
    items = [item for item in open_queue_items(vault) if not _is_index_page(item.path)]
    notes = list(_research_topic_note_times(vault))
    labels = _classified(vault, [item.path for item in items] + notes)
    items = [
        QueueItem(i.path, i.title, i.status, "normal" if i.visibility == labels[i.path] == "normal" else "private")
        for i in items
    ]
    return items, {rel: labels[rel] for rel in notes}


def private_source_stems(vault: Path) -> set[str]:
    """The file stems of the private sources, whether or not a thread already lists them."""
    items, notes = _all_sources(vault)
    private = [i.path for i in items if i.visibility != "normal"] + [p for p, v in notes.items() if v != "normal"]
    return {_stem(rel) for rel in private}


def sources(vault: Path, labels: dict[str, str] | None, full: bool) -> dict[str, Any]:
    """What the grouping run reads: the open queue items and the research topic notes.

    A queue item or topic note some thread already lists as Evidence goes under ``already_in_threads`` instead,
    so a resumed run doesn't fold it twice. The topic notes are bounded: the ``SOURCE_NOTE_LIMIT`` most recently
    touched by a research run, newest first, with ``topic_notes_omitted`` counting the rest (they stay plain
    reference). Unless ``full``, only what ``labels`` (the reader's visibility map) marks ``normal`` is listed or
    counted, and only the threads that reader may see count (as ``lab list`` shows them), so a hidden thread
    doesn't show through.
    """
    state = read_state(vault)
    items, notes = _all_sources(vault)
    seen = labels or {}

    def shown(rel: str) -> bool:
        return full or seen.get(rel) == "normal"

    def thread_shown(thread: Thread) -> bool:
        rel = paths.front_page(vault, thread.slug).relative_to(vault).as_posix()
        return full or (seen.get(rel) == "normal" and thread.visibility != "private")

    in_threads = _evidence_stems(vault, thread_shown)
    offered = [
        {"path": rel, "visibility": vis} for rel, vis in notes.items() if shown(rel) and _stem(rel) not in in_threads
    ]
    return {
        "schema_version": SOURCES_SCHEMA_VERSION,
        "state": "not-started" if state is None else state.state,
        "queue_items": [asdict(i) for i in items if shown(i.path) and _stem(i.path) not in in_threads],
        "topic_notes": offered[:SOURCE_NOTE_LIMIT],
        "topic_notes_omitted": max(0, len(offered) - SOURCE_NOTE_LIMIT),
        "already_in_threads": [i.path for i in items if shown(i.path) and _stem(i.path) in in_threads]
        + sorted(rel for rel in notes if shown(rel) and _stem(rel) in in_threads),
    }


def finish(vault: Path, *, now: _dt.datetime | None = None) -> MigrationState:
    """End the grouping: ``grouping-pending`` -> ``done``, stamped ``finished``."""
    when = ops.stamp(vault, now).replace(" ", "T")
    with ops.lab_lock(vault):
        state = read_state(vault)
        if state is None or state.state != "grouping-pending":
            raise LabError("the lab migration is not pending")
        done = replace(state, state="done", finished=when)
        _write_state_unlocked(vault, done)
    return done
