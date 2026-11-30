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
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from scout import plural
from scout.errors import LabError
from scout.kb.git_io import git_bytes
from scout.kb.privacy import own_visibility
from scout.kb.structure import split_page
from scout.lab import ops
from scout.safe_write import atomic_write_text

MARKER = ".scout-state/lab-migration.json"
MAX_MIGRATION_PROPOSALS = 8

QUEUE_DIR = "knowledge-base/research-queue"
TOPICS_PREFIX = "knowledge-base/topics/"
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


def research_topic_notes(vault: Path) -> list[str]:
    """``knowledge-base/topics/**.md`` notes still in the tree that some research run's commit touched, sorted.

    Empty when the vault is not a git repository of its own or git fails.
    """
    if not (vault / ".git").exists():
        return []
    # Bytes, decoded leniently: an old commit message that isn't UTF-8 must not fail the upgrade.
    proc = git_bytes(vault, "log", "--format=%s%x00", "--name-only")
    if proc.returncode != 0:
        return []
    found: set[str] = set()
    in_research = False
    for line in proc.stdout.decode("utf-8", errors="replace").split("\n"):
        if "\0" in line:
            in_research = bool(RESEARCH_SUBJECT_RE.match(line.split("\0", 1)[0]))
        elif in_research and line.startswith(TOPICS_PREFIX) and line.endswith(".md") and (vault / line).is_file():
            found.add(line)
    return sorted(found)


# --- the step --------------------------------------------------------------------------


def before_the_lab_body(items: list[QueueItem]) -> str:
    """The ``## Before the lab`` text: private items are counted, never named."""
    lines = [OPENING, "", "Open when the Lab started:"]
    hidden = sum(1 for item in items if item.visibility == "private")
    lines.extend(f"- [[{Path(item.path).stem}]] — {item.title}" for item in items if item.visibility != "private")
    if hidden:
        lines.append(f"- {plural.count(hidden, 'private item')}, not listed.")
    if not items:
        lines.append("No open items.")
    return "\n".join(lines) + "\n"


def migrate(vault: Path, *, now: _dt.datetime | None = None) -> dict[str, Any]:
    """Move ``vault`` onto the Lab once; with a marker present, read and write nothing.

    "Before the lab" is written before the marker, so a step cut short between the two runs again in full.
    """
    state = read_state(vault)
    if state is not None:
        return {"migrated": False, "state": state.state}
    when = ops.stamp(vault, now).replace(" ", "T")
    items = open_queue_items(vault)
    notes = research_topic_notes(vault)
    if not items and not notes:
        write_state(vault, MigrationState("done", when, when, [], []))
        return {"migrated": False, "state": "done"}
    ops.set_before_the_lab(vault, before_the_lab_body(items))
    write_state(vault, MigrationState("grouping-pending", when, None, [], [item.path for item in items]))
    return {"migrated": True, "open_items": len(items), "topic_notes": len(notes)}
