"""Writing the Scout folder for ``scoutctl try``: today's action items and one page per project.

The folder is the real vault's first draft, so it only ever lands on a place that is empty or was made by an earlier
``try`` (the ``.scout-try.json`` marker). A marker records the sha256 of every file written, which is how a re-run
tells a file it can replace from one the user has since edited. A folder that ``scoutctl setup`` has finished
(``scout-config.yaml`` or ``.scout-state``) or anything else is refused before a single byte is written.

Item-derived text is untrusted: it is neutralised by :func:`_inline` before it reaches Markdown, so the only
``[[...]]`` in the output are the ``[[slug]]`` links this module emits itself.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from enum import Enum
from pathlib import Path, PurePosixPath

from scout.first_run.claude import Briefing, Entry, _sanitize
from scout.first_run.model import Item, SourceReport
from scout.ids import new_short_prefix
from scout.safe_write import atomic_write_text

MARKER = ".scout-try.json"
SCHEMA_VERSION = 1
FINDER_METADATA = frozenset({".DS_Store", ".localized", "Icon\r"})
INSTALLED_NAMES = ("scout-config.yaml", ".scout-state")
GIT_KINDS = frozenset({"todo", "branch"})
OPEN_THREADS_MAX = 10
FOCUS_MAX, TODO_MAX, WATCHING_MAX = 5, 10, 3
# Page stems a project page must not take: `[[stem]]` links resolve by basename vault-wide, so a project named after
# a file `scoutctl setup` seeds (plugin/templates) would make those links ambiguous. No index.md, ever.
RESERVED_SLUGS = frozenset(
    {
        "projects",
        "index",
        "people",
        "channels",
        "topics",
        "sources",
        "meetings",
        "inbox",
        "knowledge-base",
        "session-log",
        "review-queue",
        "schema",
        "scout-mistake-audit",
        "connector-probes",
        "kb-page-standard",
    }
)
DEFAULT_SUMMARY = "Seen in your recent work; Scout will fill this in once it runs."
INDEX_FALLBACK = "Seen in your recent work."
RUN_NOTES = "🪵 Run notes & connector availability"
KIND_LABEL = {
    "session_open": "coding sessions",
    "session_ask": "coding-session questions",
    "branch": "git branches",
    "todo": "code to-dos",
    "checkbox": "checkbox items",
    "note_line": "note lines",
}
PROJECTS_INDEX = "knowledge-base/projects/projects.md"


class TargetState(Enum):
    NEW = "new"  # missing, or empty apart from Finder metadata
    OURS = "ours"  # made by an earlier `scoutctl try`
    INSTALLED = "installed"  # `scoutctl setup` has run here
    FOREIGN = "foreign"  # anything else, including a symlink or a plain file


class TargetRefused(Exception):
    """The target folder is not one ``try`` may write to; nothing was written."""

    def __init__(self, state: TargetState, vault: Path | None = None) -> None:
        super().__init__(
            f"{vault or 'the target'} is {state.value}: scoutctl try only writes to a new or its own folder"
        )
        self.state = state


@dataclass
class WriteResult:
    written: list[str] = field(default_factory=list)
    kept_edited: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def is_try_marker(path: Path) -> bool:
    """True for a real ``try`` marker: a plain file (not a link, copy target or folder) holding a JSON object with a
    ``schema_version``. A corrupt or hand-made marker doesn't make a folder ``try``'s own (setup relies on this too).
    """
    try:
        if path.is_symlink() or not path.is_file():
            return False
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and "schema_version" in raw


def target_state(vault: Path) -> TargetState:
    if vault.is_symlink():
        return TargetState.FOREIGN
    if not os.path.lexists(vault):
        return TargetState.NEW
    if not vault.is_dir():
        return TargetState.FOREIGN
    try:
        names = {p.name for p in vault.iterdir()}
    except OSError:
        return TargetState.FOREIGN
    if names <= FINDER_METADATA:
        return TargetState.NEW
    if any(n in names for n in INSTALLED_NAMES):
        return TargetState.INSTALLED
    if MARKER in names and is_try_marker(vault / MARKER):
        return TargetState.OURS
    return TargetState.FOREIGN


# --- neutralising untrusted text ---------------------------------------------------------------------------------


def _inline(text: str) -> str:
    """Item-derived text as plain, inert one-line Markdown (no links, wikilinks, code, table bars, bold or strike)."""
    text = _sanitize(text)
    for bad in ("**", "~~"):
        text = text.replace(bad, " ")
    return " ".join(text.split())


def _title(text: str) -> str:
    return _inline(text).replace(" — ", " - ").replace(" – ", " - ")


def _yaml_scalar(text: str) -> str:
    text = " ".join(text.split())
    plain = re.fullmatch(r"[A-Za-z][A-Za-z0-9._/ -]*", text) and text.lower() not in {
        "true",
        "false",
        "null",
        "yes",
        "no",
        "on",
        "off",
    }
    return text if plain and not text.endswith(" ") else json.dumps(text, ensure_ascii=False)


# --- slugs -----------------------------------------------------------------------------------------------------------


def _slug_map(names: set[str]) -> dict[str, str]:
    """Project name -> unique page slug. Deterministic: names are taken in sorted order, collisions get ``-2``, ..."""
    taken: set[str] = set()
    out: dict[str, str] = {}
    for name in sorted(names):
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "misc"
        slug, n = base, 2
        while slug in taken or slug in RESERVED_SLUGS:
            slug, n = f"{base}-{n}", n + 1
        taken.add(slug)
        out[name] = slug
    return out


# --- rendering ---------------------------------------------------------------------------------------------------


def _task_lines(
    entry: Entry, items_by_id: dict[str, Item], slugs: dict[str, str], prefixes: Iterator[str]
) -> list[str]:
    known = [items_by_id[i] for i in entry.item_ids if i in items_by_id]
    if not known:
        return []
    title = _title(entry.title) or "Untitled"
    body = _inline(entry.body)
    line = (
        f"- [ ] [#{next(prefixes)}] **{title}**"
        + (f" — {body}" if body else "")
        + f" · → [[{slugs[known[0].project]}]]"
    )
    refs: list[str] = []
    for item in known:
        ref = _inline(item.ref)
        if ref and ref not in refs:
            refs.append(ref)
    return [line] + ([f"  - Refs: {' · '.join(refs)}"] if refs else [])


def render_daily(
    briefing: Briefing,
    items_by_id: dict[str, Item],
    *,
    day: date,
    now_local: datetime,
    tz_label: str,
    prefixes: Iterator[str],
    slugs: dict[str, str] | None = None,
) -> str:
    """Today's action-items file. Every section heading is written, empty or not (the layout check wants them)."""
    slugs = slugs or _slug_map({i.project for i in items_by_id.values()})
    out = [f"# Action Items — {day.isoformat()}", ""]
    for heading, entries in (
        ("💡 Today's Focus", briefing.focus[:FOCUS_MAX]),
        ("🟡 To Do", briefing.todo[:TODO_MAX]),
        ("🟢 Watching", briefing.watching[:WATCHING_MAX]),
    ):
        out += [f"## {heading}", ""]
        lines = [ln for e in entries for ln in _task_lines(e, items_by_id, slugs, prefixes)]
        out += [*lines, ""] if lines else []
    out += [
        f"## {RUN_NOTES}",
        "",
        f"- **{now_local.strftime('%Y-%m-%d %H:%M')} {tz_label}** (first look) — "
        f"{len(items_by_id)} items from your Mac. "
        "Connectors: none yet — run scoutctl setup to connect calendar, email, Slack and tickets.",
        "",
    ]
    return "\n".join(out)


def _first_sentence(text: str) -> str:
    m = re.match(r"(.+?[.!?])(?:\s|$)", text)
    return m.group(1) if m else text


def render_project(name: str, summary: str | None, items: list[Item], *, day: date) -> str:
    clean = " ".join(name.split())
    fm = ["---", f"name: {_yaml_scalar(clean)}", "type: project", "status: active", "priority: medium"]
    if any(i.kind in GIT_KINDS for i in items):
        fm.append(f"repo: {_yaml_scalar(clean)}")
    fm.append("---")
    what = _inline(summary) if summary else ""
    threads: list[str] = []
    for item in sorted(items, key=lambda i: i.at, reverse=True)[:OPEN_THREADS_MAX]:
        ref = _inline(item.ref)
        threads.append(f"- {_inline(item.text)}" + (f" — {ref}" if ref else ""))
    kinds = Counter(i.kind for i in items)
    sources = ", ".join(f"{n} {KIND_LABEL.get(k, k)}" for k, n in kinds.most_common())
    body = [
        "",
        f"# {_inline(clean) or 'Project'}",
        "",
        "## What it is",
        "",
        what or DEFAULT_SUMMARY,
        "",
        "## Open threads",
        "",
        *threads,
        "",
        "## Sources",
        "",
        f"- Found by scoutctl try on {day.isoformat()}: {sources}.",
        "",
    ]
    return "\n".join(fm + body)


def _render_index(slugs: dict[str, str], summaries: dict[str, str]) -> str:
    lines = ["# Projects", ""]
    for name, slug in sorted(slugs.items(), key=lambda kv: kv[1]):
        summary = _inline(summaries.get(name, ""))
        lines.append(f"- [[{slug}]] — {_first_sentence(summary) if summary else INDEX_FALLBACK}")
    return "\n".join(lines) + "\n"


# --- the folder --------------------------------------------------------------------------------------------------


def _prefixes() -> Iterator[str]:
    used: set[str] = set()
    while True:
        tag = new_short_prefix(exclude=used)
        used.add(tag)
        yield tag


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _disk_sha(path: Path) -> str | None:
    """sha256 of a regular file, or None when it is missing, a link or anything else."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _safe_rel(rel: str) -> bool:
    p = PurePosixPath(rel)
    return bool(rel) and not p.is_absolute() and ".." not in p.parts and rel != MARKER


def _load_marker(vault: Path) -> dict[str, object]:
    try:
        raw = json.loads((vault / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise TargetRefused(TargetState.FOREIGN, vault) from None
    files = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        raise TargetRefused(TargetState.FOREIGN, vault)
    return raw


def _hashes(raw: object) -> dict[str, str]:
    """The ``rel -> sha256`` entries of a marker field that are safe relative paths; anything else is ignored."""
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str) and _safe_rel(k)}


def _parents_are_plain(vault: Path, rel: str) -> bool:
    cur = vault
    for part in PurePosixPath(rel).parts[:-1]:
        cur = cur / part
        if cur.is_symlink() or (os.path.lexists(cur) and not cur.is_dir()):
            return False
    return True


def _rmdirs(vault: Path, rel: str) -> None:
    cur = (vault / rel).parent
    while cur != vault and vault in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            return
        cur = cur.parent


def write_vault(
    vault: Path,
    briefing: Briefing,
    items: list[Item],
    reports: list[SourceReport],
    *,
    now: datetime,
    tz: tzinfo,
    engine_version: str,
) -> WriteResult:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    state = target_state(vault)
    if state not in (TargetState.NEW, TargetState.OURS):
        raise TargetRefused(state, vault)
    old_marker = _load_marker(vault) if state is TargetState.OURS else {}
    files = _hashes(old_marker.get("files"))
    old_pending = _hashes(old_marker.get("pending"))  # left by a run that crashed between a write and its record

    now_local = now.astimezone(tz)
    day = now_local.date()
    tz_label = now_local.strftime("%Z")
    items_by_id = {i.id: i for i in items if i.id}
    slugs = _slug_map({i.project for i in items})
    by_project: dict[str, list[Item]] = {}
    for item in items:
        by_project.setdefault(item.project, []).append(item)

    planned: dict[str, str] = {
        f"action-items/action-items-{day.isoformat()}.md": render_daily(
            briefing,
            items_by_id,
            day=day,
            now_local=now_local,
            tz_label=tz_label,
            prefixes=_prefixes(),
            slugs=slugs,
        ),
        PROJECTS_INDEX: _render_index(slugs, briefing.summaries),
    }
    for name, slug in slugs.items():
        planned[f"knowledge-base/projects/{slug}/{slug}.md"] = render_project(
            name, briefing.summaries.get(name), by_project[name], day=day
        )

    for rel in (*planned, *files):
        if not _parents_are_plain(vault, rel):
            raise TargetRefused(TargetState.FOREIGN, vault)

    # A file is ours when it still holds what we recorded, or what a crashed run was about to record (pending).
    ours = {rel: {h for h in (files.get(rel), old_pending.get(rel)) if h} for rel in planned}
    pending = {**old_pending, **{rel: _sha(text) for rel, text in planned.items()}}

    def save(created: str | None) -> None:
        _write_marker(vault, _marker(briefing, reports, now, engine_version, files, created, pending))

    prior = old_marker.get("created_at")
    created = prior if isinstance(prior, str) else None
    save(created)  # claims a NEW folder, and lists what is about to be written before any of it is

    result = WriteResult()
    for rel in sorted(planned):
        path = vault / rel
        if os.path.lexists(path) and _disk_sha(path) not in ours[rel]:
            result.kept_edited.append(rel)
            pending.pop(rel, None)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, planned[rel])
        files[rel] = pending.pop(rel)
        result.written.append(rel)
        save(created)

    for rel in sorted(files.keys() - planned.keys()):
        path = vault / rel
        if not os.path.lexists(path):
            del files[rel]
        elif _disk_sha(path) == files[rel]:
            path.unlink()
            _rmdirs(vault, rel)
            del files[rel]
            result.removed.append(rel)
        else:  # edited: left alone, and still recorded so the folder's origin survives
            result.kept_edited.append(rel)

    pending.clear()
    save(created)
    result.kept_edited.sort()
    return result


def _marker(
    briefing: Briefing,
    reports: list[SourceReport],
    now: datetime,
    engine_version: str,
    files: dict[str, str],
    created_at: str | None,
    pending: dict[str, str],
) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "engine_version": engine_version,
        "created_at": created_at or now.isoformat(),
        "updated_at": now.isoformat(),
        "local_only": briefing.by == "local",
        "counts": {r.name: dict(r.counts) for r in reports},
        "files": dict(sorted(files.items())),
        "pending": dict(sorted(pending.items())),
    }


def _write_marker(vault: Path, data: dict[str, object]) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    atomic_write_text(vault / MARKER, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
