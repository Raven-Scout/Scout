"""Writing the Scout folder for ``scoutctl try``: today's action items and one page per project.

The folder is the real vault's first draft, so it only ever lands on a place that is empty or was made by an earlier
``try`` (the ``.scout-try.json`` marker). A marker records the sha256 of every file written, which is how a re-run
tells a file it can replace from one the user has since edited, and the page name each project was given, which no
other project ever gets. A folder that ``scoutctl setup`` has finished (``scout-config.yaml`` or ``.scout-state``) or
anything else is refused before a single byte is written.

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

from scout import layout
from scout.config import DEFAULT_SPACES, default_space
from scout.first_run.claude import Briefing, Entry, _sanitize
from scout.first_run.model import TRY_MARKER, Item, SourceReport
from scout.ids import new_short_prefix
from scout.safe_write import atomic_write_text

MARKER = TRY_MARKER
# What a first write of the marker leaves behind if the process is killed during it (scout.safe_write's temp name).
_MARKER_TEMP = re.compile(re.escape(f".{MARKER}.") + r"[0-9a-f]{12}\.tmp")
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
        "meeting-home-template",
        # The vault's own map (layout v2), by the name it is seeded under and as a slug.
        "README",
        "readme",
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
# Layout v2 (ADR 0011): project pages go in the default space, where `scoutctl setup` then leaves them. No
# scout-config.yaml exists yet, so the default space is the engine's own.
PROJECTS_DIR = layout.space_dir(default_space(DEFAULT_SPACES).key, "projects")
PROJECTS_INDEX = f"{PROJECTS_DIR}/projects.md"


class TargetState(Enum):
    NEW = "new"  # missing, or empty apart from Finder metadata
    OURS = "ours"  # made by an earlier `scoutctl try`
    INSTALLED = "installed"  # `scoutctl setup` has run here
    FOREIGN = "foreign"  # anything else, including a symlink or a plain file


class TargetRefused(Exception):
    """The target folder is not one ``try`` may write to; nothing was written.

    ``blocked``: the path (relative to the folder) of a file or link of the user's where ``try`` needs a folder.
    """

    def __init__(self, state: TargetState, vault: Path | None = None, blocked: str | None = None) -> None:
        super().__init__(
            f"{vault or 'the target'} is {state.value}: scoutctl try only writes to a new or its own folder"
        )
        self.state = state
        self.blocked = blocked


@dataclass
class WriteResult:
    written: list[str] = field(default_factory=list)
    kept_edited: list[str] = field(default_factory=list)
    kept_briefing: bool = False  # today's briefing from Claude was left in place, and nothing else was touched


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


def is_leftover(path: Path) -> bool:
    """True for something that doesn't make a folder the user's: Finder metadata, or half a first marker."""
    if path.name in FINDER_METADATA:
        return True
    return bool(_MARKER_TEMP.fullmatch(path.name)) and _is_plain_file(path)


def _is_plain_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def target_state(vault: Path) -> TargetState:
    """What ``vault`` is. ``os.path`` tests, which don't raise on a folder that can't be read: that one is FOREIGN."""
    if os.path.islink(vault):
        return TargetState.FOREIGN
    try:
        os.lstat(vault)
    except (FileNotFoundError, NotADirectoryError):
        return TargetState.NEW
    except OSError:
        return TargetState.FOREIGN
    if not os.path.isdir(vault):
        return TargetState.FOREIGN
    try:
        names = set(os.listdir(vault))
    except OSError:
        return TargetState.FOREIGN
    if all(is_leftover(vault / name) for name in names):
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


_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _slug_map(names: set[str], recorded: dict[str, str] | None = None, taken: set[str] | None = None) -> dict[str, str]:
    """Project name -> unique page slug.

    A name in ``recorded`` (name -> slug, from earlier runs) keeps its slug. Every other name is given one that is in
    neither ``recorded`` nor ``taken``, so a page never passes to another project: new names in sorted order,
    collisions get ``-2``, ...
    """
    recorded = recorded or {}
    used = set(recorded.values()) | (taken or set())
    out = {name: recorded[name] for name in names if name in recorded}
    for name in sorted(names - out.keys()):
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "misc"
        slug, n = base, 2
        while slug in used or slug in RESERVED_SLUGS:
            slug, n = f"{base}-{n}", n + 1
        used.add(slug)
        out[name] = slug
    return out


# --- rendering ---------------------------------------------------------------------------------------------------


def _task_lines(entry: Entry, items_by_id: dict[str, Item], slugs: dict[str, str], tags: Iterator[str]) -> list[str]:
    known = [items_by_id[i] for i in entry.item_ids if i in items_by_id]
    if not known:
        return []
    title = _title(entry.title) or "Untitled"
    body = _inline(entry.body)
    line = f"- [ ] [#{next(tags)}] **{title}**" + (f" — {body}" if body else "") + f" · → [[{slugs[known[0].project]}]]"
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
    tags: Iterator[str],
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
        lines = [ln for e in entries for ln in _task_lines(e, items_by_id, slugs, tags)]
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


def _render_index(summary_of: dict[str, str]) -> str:
    """The projects page: every page's slug with its summary (empty when there is none)."""
    lines = ["# Projects", ""]
    for slug, raw in sorted(summary_of.items()):
        summary = _inline(raw)
        lines.append(f"- [[{slug}]] — {_first_sentence(summary) if summary else INDEX_FALLBACK}")
    return "\n".join(lines) + "\n"


# --- the folder --------------------------------------------------------------------------------------------------


def _item_tags() -> Iterator[str]:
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


def _in_the_way(vault: Path, rel: str) -> str | None:
    """The first folder on the way to ``rel`` that is a link or not a folder (relative to ``vault``), or None."""
    cur = vault
    for part in PurePosixPath(rel).parts[:-1]:
        cur = cur / part
        if cur.is_symlink() or (os.path.lexists(cur) and not cur.is_dir()):
            return cur.relative_to(vault).as_posix()
    return None


# A marker written before layout v2 has its pages right under knowledge-base/projects/.
_PROJECT_PAGE = re.compile(rf"(?:{re.escape(PROJECTS_DIR)}|knowledge-base/projects)/([^/]+)/\1\.md")


def _recorded_slugs(marker: dict[str, object]) -> dict[str, str]:
    """Project name -> the slug its page was given by an earlier run: the marker's ``slugs``, then what Claude's
    recorded summaries show. A slug claimed twice stays with its first claimant."""
    claims: list[tuple[str, str]] = []
    raw = marker.get("slugs")
    if isinstance(raw, dict):
        claims += sorted((k, v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str))
    claims += sorted((s["project"], slug) for slug, s in _claude_summaries(marker.get("claude_summaries")).items())
    out: dict[str, str] = {}
    for name, slug in claims:
        if name not in out and slug not in out.values() and _SLUG.fullmatch(slug) and slug not in RESERVED_SLUGS:
            out[name] = slug
    return out


def _claude_summaries(raw: object) -> dict[str, dict[str, str]]:
    """The marker's record of what Claude wrote about each project: ``slug -> {"project", "text"}``."""
    if not isinstance(raw, dict):
        return {}
    return {
        slug: {"project": s["project"], "text": s["text"]}
        for slug, s in raw.items()
        if isinstance(slug, str)
        and isinstance(s, dict)
        and isinstance(s.get("project"), str)
        and isinstance(s.get("text"), str)
    }


@dataclass
class _Layout:
    """Where this run's files go, worked out from the folder's marker and the items."""

    state: TargetState
    marker: dict[str, object]
    files: dict[str, str]  # rel -> sha256 of what an earlier run wrote there
    slugs: dict[str, str]  # project name -> page slug, for this run's projects
    known: dict[str, str]  # every project name -> slug on record, this run's included
    today: str


def _layout(vault: Path, items: list[Item], day: date) -> _Layout:
    """Raises :class:`TargetRefused` for a folder ``try`` may not write to, or one with something in the way."""
    state = target_state(vault)
    if state not in (TargetState.NEW, TargetState.OURS):
        raise TargetRefused(state, vault)
    marker = _load_marker(vault) if state is TargetState.OURS else {}
    files = _hashes(marker.get("files"))
    recorded = _recorded_slugs(marker)
    pages = {m.group(1) for rel in files if (m := _PROJECT_PAGE.fullmatch(rel))}
    slugs = _slug_map({i.project for i in items}, recorded, pages)
    today = f"action-items/action-items-{day.isoformat()}.md"
    for rel in (today, PROJECTS_INDEX, *(_page(slug) for slug in slugs.values()), *files):
        blocked = _in_the_way(vault, rel)
        if blocked is not None:
            raise TargetRefused(TargetState.FOREIGN, vault, blocked)
    return _Layout(state=state, marker=marker, files=files, slugs=slugs, known={**recorded, **slugs}, today=today)


def _page(slug: str) -> str:
    return f"{PROJECTS_DIR}/{slug}/{slug}.md"


def check_target(vault: Path, items: list[Item], *, now: datetime, tz: tzinfo) -> None:
    """Raise :class:`TargetRefused` now if :func:`write_vault` would refuse these items, so nothing is sent first."""
    _layout(vault, items, now.astimezone(tz).date())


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
    """Write or refresh the seed folder.

    A local briefing never replaces one Claude wrote earlier the same day: then the folder is left as it is.

    Nothing is ever deleted: a project missing from this run may only be out of its window or behind a locked folder,
    and an earlier day's briefing may be the only one Claude wrote. What Claude said about a project outlives a run
    that has nothing newer from Claude, and its page name is never given to another project.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_local = now.astimezone(tz)
    day = now_local.date()
    layout = _layout(vault, items, day)
    old_marker, files, slugs, today = layout.marker, layout.files, layout.slugs, layout.today
    old_pending = _hashes(old_marker.get("pending"))  # left by a run that crashed between a write and its record

    tz_label = now_local.strftime("%Z")
    claude_wrote_today = old_marker.get("local_only") is False and today in files and _is_plain_file(vault / today)
    if briefing.by == "local" and claude_wrote_today:
        return WriteResult(kept_briefing=True)
    items_by_id = {i.id: i for i in items if i.id}
    owner = {slug: name for name, slug in layout.known.items()}
    by_claude = {
        slug: said
        for slug, said in _claude_summaries(old_marker.get("claude_summaries")).items()
        if owner.get(slug) == said["project"]
    }
    if briefing.by == "claude":
        by_claude |= {slugs[p]: {"project": p, "text": t} for p, t in briefing.summaries.items() if p in slugs}

    def summary_for(name: str, slug: str) -> str:
        said = by_claude.get(slug)
        return said["text"] if said else briefing.summaries.get(name, "")

    recorded = {m.group(1): rel for rel in files if (m := _PROJECT_PAGE.fullmatch(rel))}
    summary_of = {
        s: by_claude.get(s, {}).get("text", "") for s, rel in recorded.items() if os.path.lexists(vault / rel)
    }
    summary_of |= {slug: summary_for(name, slug) for name, slug in slugs.items()}
    by_project: dict[str, list[Item]] = {}
    for item in items:
        by_project.setdefault(item.project, []).append(item)

    planned: dict[str, str] = {
        today: render_daily(
            briefing,
            items_by_id,
            day=day,
            now_local=now_local,
            tz_label=tz_label,
            tags=_item_tags(),
            slugs=slugs,
        ),
        PROJECTS_INDEX: _render_index(summary_of),
    }
    for name, slug in slugs.items():
        planned[_page(slug)] = render_project(name, summary_of[slug], by_project[name], day=day)

    # A file is ours when it still holds what we recorded, or what a crashed run was about to record (pending).
    ours = {rel: {h for h in (files.get(rel), old_pending.get(rel)) if h} for rel in planned}
    pending = {**old_pending, **{rel: _sha(text) for rel, text in planned.items()}}

    def save(created: str | None) -> None:
        _write_marker(
            vault, _marker(briefing, reports, now, engine_version, files, created, pending, by_claude, layout.known)
        )

    prior = old_marker.get("created_at")
    created = prior if isinstance(prior, str) else None
    if layout.state is TargetState.NEW and os.path.isdir(vault):
        for leftover in vault.iterdir():
            if leftover.name not in FINDER_METADATA and is_leftover(leftover):
                leftover.unlink()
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

    for rel in [r for r in files if not os.path.lexists(vault / r)]:
        del files[rel]  # the user deleted it
    pending.clear()
    save(created)
    return result


def _marker(
    briefing: Briefing,
    reports: list[SourceReport],
    now: datetime,
    engine_version: str,
    files: dict[str, str],
    created_at: str | None,
    pending: dict[str, str],
    by_claude: dict[str, dict[str, str]],
    slugs: dict[str, str],
) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "engine_version": engine_version,
        "created_at": created_at or now.isoformat(),
        "updated_at": now.isoformat(),
        "local_only": briefing.by == "local",
        "counts": {r.name: dict(r.counts) for r in reports},
        "slugs": dict(sorted(slugs.items())),
        "claude_summaries": dict(sorted(by_claude.items())),
        "files": dict(sorted(files.items())),
        "pending": dict(sorted(pending.items())),
    }


def _write_marker(vault: Path, data: dict[str, object]) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    atomic_write_text(vault / MARKER, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
