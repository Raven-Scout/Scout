"""Gather routine pre-session data so the skill doesn't have to.

Port of ``~/Scout/scripts/pre-session-data.sh`` (#74 + #76). The bash version:

- ran ``head -5 | grep | head -1 | sed | sed`` per KB markdown file
  (4–5 subprocess forks each)
- shelled out to ``python3 -c`` twice just to JSON-encode stdin
- spawned a third Python (``ontology/parser.py``) for the tasks query

This module does the same work in one Python process. The KB date
extraction is also cached by ``(path, mtime_ns)`` at
``.scout-cache/kb-dates.cache.json`` so files unchanged since the last
run are reused without reopening (closes #76).

**Privacy labels (#453, spec §6.3).** The cache is read as the reader the
environment names (``resolve_reader(None, os.environ)``: ``autonomous`` in a
scheduled run), and as ``autonomous`` when that is the ``owner``: the file is
the next run's input whoever writes it. Every KB path and every task in it carries its
``visibility`` from the engine classifier, the same label ``scoutctl kb``
gives. Tasks come from the engine's labelled ``KnowledgeGraph`` in process,
not the vault ``parser.py`` shim, so nothing depends on PATH. A reader that
sees nothing (``agent:*``) gets empty KB fields and no git log. A
``delegate:<id>`` reader (#550 §4.1) gets the KB dates, commits and tasks it
may see, and nothing from Linear, the daily files or past-due tasks: those mix
in lines about private notes, which only a delegate mirror's redaction (V2)
takes out.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from scout import config as scout_config
from scout import paths, safe_write
from scout.kb.privacy import FULL_READERS, reads_any, under_from_agents
from scout.kb.read import visibility_map
from scout.kb.reader import resolve_reader
from scout.linear_activity import OwnActivity, fetch_own_activity

OUTPUT_FILENAME = "session-context.json"
KB_DATES_CACHE_FILENAME = "kb-dates.cache.json"
# Kept as a named export for back-compat; the runtime default is the
# CONFIGURED zone (tz_name=None -> scout.config.resolve_timezone, #207).
DEFAULT_TZ = scout_config.DEFAULT_TIMEZONE
# A `scoutctl kb delta --since` duration (<n>h, <n>d or <n>w).
DEFAULT_GIT_LOG_LOOKBACK = "12h"
PR_LIST_LIMIT = 10
# `--review-requested @me` expands team membership, so the list runs longer than
# the authored one, and `action-items check-review-requests` only sees what is
# fetched here (#404).
REVIEW_REQUEST_LIMIT = 50
KB_HEAD_SCAN_LINES = 5
MAINTAINER_ROWS = 15
MAINTAINER_DEADLINE_S = 25.0

# Match the bash find filter: skip */ontology/* and *archive*.
_SKIP_PATH_FRAGMENTS = ("/ontology/", "archive", "/from-agents/")  # from-agents: agents' accepted text (#550 V4b2)

# Mirrors the *intent* of the bash's ``grep -i 'last updated\|last verified'``
# followed by ``sed 's/.*: *//'``. The bash sed is greedy on the LAST colon,
# which silently truncates dates that contain a colon (e.g. "2:30 PM"). Here
# we anchor on the "last updated/verified" label, eat any markdown bold
# markers, then take everything after the first colon — preserving dates with
# embedded times instead of corrupting them.
_LAST_UPDATED_RE = re.compile(
    r"(?:last\s+updated|last\s+verified)[\s*]*:[\s*]*(.*?)\s*$",
    re.IGNORECASE,
)


@dataclass
class SessionContext:
    generated_at: str
    session_type: str
    # The ids of the owner's Telegram messages a scheduled run should answer (pending, failed, or dispatched past
    # the timeout), ascending. Ids only: this file is run-writable, so a run reads the words with
    # `scoutctl telegram pending`, from the protected ledger (phases/connectors/telegram.md).
    telegram_pending: list[int] = field(default_factory=list)
    # The digests the action-items phase reads instead of reading and counting itself (#931 part 2), each a few KB
    # at most, computed for today in the vault's timezone. The mistake audit's Open patterns
    # (scout.action_items.audit_digest: {"status", "total", "truncated", "patterns": [...]}; None when it couldn't
    # be computed; empty for a reader other than the owner's runs).
    open_audit_patterns: dict[str, Any] | None = field(default_factory=dict)
    # Each open task entity's surface_rule applied to today (scout.action_items.surface_rules): {"date", "live",
    # "judge", "muted", "counts", "truncated"}, from the personal_tasks below.
    surface_triggers: dict[str, Any] = field(default_factory=dict)
    # Open rows in the newest daily file on or before today and in the backlog, and the day-planning line's counts
    # (scout.action_items.day_counts). None when they couldn't be computed.
    day_counts: dict[str, Any] | None = field(default_factory=dict)
    # These three come next so a plain Read of the file reaches them before the long kb_file_dates.
    # Each active project's Go deeper map and its knowledge/ notes with their as_of: read the ones a
    # front page edit touches first (scout.scripts.session_context_kb.project_knowledge).
    # {"projects": [...], "total", "truncated"}.
    project_knowledge: dict[str, Any] = field(default_factory=dict)
    # Leave states, and role and manager relations for the people today's items name, plus the
    # owner's managers (session_context_kb.people_context): the leave and leadership-ping rules.
    people_context: dict[str, Any] = field(default_factory=dict)
    # The lab's threads (session_context_kb.lab_block): status, question counts, unanswered owner
    # comments, planned/due experiments. {"schema_version", "threads": [...], "needs_you": {...}}.
    lab: dict[str, Any] = field(default_factory=dict)
    # The changes to notes the owner took back (`scoutctl kb undo`) that still stand, newest first, each labelled, with
    # the owner's reason and the change as a diff (session_context_kb.undone_changes): {"changes", "total",
    # "truncated"}. A run doesn't make one again without new evidence. None when git couldn't say.
    undone_changes: dict[str, Any] | None = field(default_factory=dict)
    # Optional engine-precomputed graph context per active project (Arm C / kb.precompute_graph_context):
    # typed + co-mentioned people, ranked knowledge/ notes, and open link gaps; {} when disabled.
    graph_context: dict[str, Any] = field(default_factory=dict)
    # The vault's commits since DEFAULT_GIT_LOG_LOOKBACK, newest first, labelled (see get_git_recent).
    git_recent: list[dict[str, Any]] = field(default_factory=list)
    # {path: {"last_updated": ..., "visibility": "normal" | "private"}}
    kb_file_dates: dict[str, dict[str, str]] = field(default_factory=dict)
    # What waits on the owner in the public repositories they maintain (scout.maintainer.fetch), briefings and
    # consolidations only: {"rows": [...], "total", "elsewhere", "problems"}; titles are contributors' text. {} when
    # GitHub isn't connected or it couldn't be read.
    maintainer_waiting: dict[str, Any] = field(default_factory=dict)
    pr_authored: list[dict] = field(default_factory=list)
    pr_review_requested: list[dict] = field(default_factory=list)
    # One row per task entity that isn't finished: its frontmatter fields, "path" and "visibility".
    personal_tasks: list[dict[str, Any]] = field(default_factory=list)
    # The user's own Linear actions since the last run (scout.linear_activity): one row per issue,
    # {"identifier", "title", "url", "state", "actions", "last_at"}. None unless the status is
    # "fetched"; `action-items check-linear-delta` then asks the session for the report instead.
    linear_own_activity: list[dict[str, Any]] | None = None
    linear_own_activity_since: str = ""
    # "fetched" | "no_key" | "failed: <why>" | "skipped" (a reader that sees nothing) |
    # "skipped: <type> session" (dreaming and research don't report it)
    linear_own_activity_status: str = ""
    linear_own_activity_truncated: bool = False  # a fetch limit cut it: the session looks past it
    # Open issues assigned to the user with a due date, from the same fetch; None unless fetched.
    # `action-items check-tier-ceiling` names each one with no task line.
    linear_assigned_due: list[dict[str, Any]] | None = None
    # Every 🔴 project, labelled, with the Slack channels its `slack_channels:` frontmatter declares:
    # {"project", "path", "visibility", "channels": [{"id", "name"}]}. `action-items check-red-polls`.
    red_project_channels: list[dict[str, Any]] = field(default_factory=list)
    # Today's file as it stood before the session: its 🪵 Run notes entries' first lines and the lines
    # under the digest's `### Your Linear Activity`. The two checks count only what this run adds.
    run_notes_before: list[str] = field(default_factory=list)
    linear_report_before: list[str] = field(default_factory=list)
    # Each past-due 🔴/🟡 task (and each one *Past-Due Tasks Step Down* parked) on the newest daily file
    # on or before today, with its quiet days and branch (hold | step_down | park): see
    # scout.action_items.past_due. None when it couldn't be computed; `action-items check-demotion`.
    past_due_tasks: list[dict[str, Any]] | None = field(default_factory=list)
    past_due_source: str = ""  # the date of the daily file they were read from
    # The KB notes changed in the last few days that no run has re-verified since, most consequential
    # first, each labelled: the dreaming fact-check pass's work list (scout.kb.fact_check). None when it
    # couldn't be computed; `kb check-fact-check` holds a deep-work run to it before it commits.
    fact_check_targets: list[dict[str, Any]] | None = field(default_factory=list)
    # What the owner's agents changed in today's file (#550 V4b, spec §7.1b), read from the signed inbox state,
    # never from git messages a run could forge: {"delegate", "op", "tag", "date", "commit", "ulid", "at"}.
    # Ids only: agent text never reaches a run. `phases/core/action-items.md` credits these, never the owner.
    # And what the owner accepted in `inbox review` today or yesterday, with "review": true:
    # {"delegate", "landing", "path", "visibility", "subject", "batch", "commit", "ulid", "at"}.
    delegate_changes: list[dict[str, Any]] = field(default_factory=list)
    # How many research notes from agents wait for the owner's review (scout.research_review). The number alone: a run
    # may not read the notes, nor be told what they are about.
    unaccepted_research: int = 0


# ----- KB date extraction with mtime cache --------------------------------


@dataclass(frozen=True)
class _KbEntry:
    mtime_ns: int
    last_updated: str  # empty string means "no line found" (still cached!)


def _kb_path_excluded(rel_posix: str) -> bool:
    return under_from_agents(rel_posix) or any(frag in rel_posix for frag in _SKIP_PATH_FRAGMENTS)


def extract_last_updated(path: Path) -> str:
    """Read the first ``KB_HEAD_SCAN_LINES`` lines and return the cleaned date string.

    Replaces ``head -5 | grep | head -1 | sed | sed`` — one file open instead
    of a 4-subprocess pipeline.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, raw in enumerate(f):
                if i >= KB_HEAD_SCAN_LINES:
                    break
                m = _LAST_UPDATED_RE.search(raw)
                if m:
                    return m.group(1).strip()
    except OSError:
        pass
    return ""


def _load_kb_dates_cache(cache_path: Path) -> dict[str, _KbEntry]:
    if not cache_path.exists():
        return {}
    try:
        with cache_path.open("r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, _KbEntry] = {}
    for rel, payload in raw.items():
        if not isinstance(payload, dict):
            continue
        try:
            out[rel] = _KbEntry(
                mtime_ns=int(payload["mtime_ns"]),
                last_updated=str(payload.get("last_updated", "")),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _write_kb_dates_cache(cache_path: Path, entries: dict[str, _KbEntry]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {rel: asdict(entry) for rel, entry in entries.items()}
    with contextlib.suppress(OSError):
        safe_write.atomic_write_text(cache_path, json.dumps(payload))


def gather_kb_file_dates(
    kb_root: Path,
    *,
    scout_dir: Path,
    cache_path: Path,
) -> dict[str, str]:
    """Return ``{relpath: last_updated_string}`` for KB files that have a date line.

    Uses the cache for unchanged files (mtime match) and only opens the files
    whose mtime moved. Output dict only includes files with a non-empty
    ``last_updated`` value, matching the bash behavior.
    """
    if not kb_root.is_dir():
        return {}

    cached = _load_kb_dates_cache(cache_path)
    next_cache: dict[str, _KbEntry] = {}
    out: dict[str, str] = {}

    for md_file in sorted(kb_root.rglob("*.md")):
        try:
            rel = md_file.relative_to(scout_dir).as_posix()
        except ValueError:
            continue
        if _kb_path_excluded(rel):
            continue
        try:
            mtime_ns = md_file.stat().st_mtime_ns
        except OSError:
            continue
        prior = cached.get(rel)
        if prior is not None and prior.mtime_ns == mtime_ns:
            entry = prior
        else:
            entry = _KbEntry(mtime_ns=mtime_ns, last_updated=extract_last_updated(md_file))
        next_cache[rel] = entry
        if entry.last_updated:
            out[rel] = entry.last_updated

    _write_kb_dates_cache(cache_path, next_cache)
    return out


# ----- side-effect helpers ------------------------------------------------


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: int = 10) -> str:
    """Run *cmd* and return stdout. Returns "" on any failure — never raises."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            cwd=str(cwd) if cwd is not None else None,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def get_git_recent(
    scout_dir: Path, since: str = DEFAULT_GIT_LOG_LOOKBACK, reader: str | None = None
) -> list[dict[str, Any]]:
    """The vault's commits since ``since``, each labelled, from ``scout.kb.delta``.

    Was ``git log --oneline``, whose subjects can name private notes with no
    label. Each row is ``{"sha", "subject", "visibility", "paths": [{"path",
    "visibility"}], "line"}``. A commit is ``private`` when any path it touched
    is, or when its paths are unknown (a shallow-clone boundary). ``line`` is
    the text form, prefixed ``[private] `` for a private commit. Empty for a
    reader that sees nothing, without a ``.git`` dir, and on any failure.
    """
    from scout.kb.delta import delta

    who = reader if reader is not None else resolve_reader(None, os.environ)
    if not reads_any(who) or not (scout_dir / ".git").exists():
        return []
    try:
        commits = delta(scout_dir, who, since, with_diff=False)
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for c in commits:
        paths = [{"path": p, "visibility": label.visibility} for p, label in c.paths]
        private = c.shallow_boundary or any(p["visibility"] != "normal" for p in paths)
        visibility = "private" if private else "normal"
        line = f"{'[private] ' if private else ''}{c.sha[:7]} {c.subject}"
        rows.append({"sha": c.sha, "subject": c.subject, "visibility": visibility, "paths": paths, "line": line})
    return rows


def _gh_json(args: list[str], timeout: int = 10) -> list[dict]:
    """Invoke ``gh`` and parse the JSON array on stdout; on any failure return [] and say so on stderr.

    The runner sends stderr to the run's log, so a failed fetch no longer looks like an empty list there. The
    line leaves gh's own words out: the log's tail is read for a usage limit, and gh has rate limits of its own.
    """
    try:
        parsed = json.loads(_run(["gh", *args], timeout=timeout))
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return parsed
    call = " ".join(args[:3])
    print(f"pre-session-data: `gh {call}` failed; its empty list doesn't mean there are none", file=sys.stderr)
    return []


def get_pr_authored() -> list[dict]:
    """The owner's open PRs in every repo, newest activity first. ``gh search prs`` and not ``gh pr list``, which
    looks at one repo and has no ``repository`` field; the search has no ``reviewDecision`` (`gh pr view` does)."""
    return _gh_json(
        [
            "search",
            "prs",
            "--author",
            "@me",
            "--state",
            "open",
            "--json",
            "number,title,url,repository,isDraft,updatedAt",
            "--sort",
            "updated",
            "--limit",
            str(PR_LIST_LIMIT),
        ]
    )


def get_pr_review_requested() -> list[dict]:
    return _gh_json(
        [
            "search",
            "prs",
            "--review-requested",
            "@me",
            "--state",
            "open",
            "--json",
            "number,title,url,repository",
            "--limit",
            str(REVIEW_REQUEST_LIMIT),
        ]
    )


def get_maintainer_waiting(scout_dir: Path, session_type: str, now: datetime) -> dict[str, Any]:
    """What waits on the owner in the repositories setup asked for, the public ones they can merge in.

    Only repositories the owner named: a run never goes looking for more. {} on any failure, with a line on stderr.
    """
    from scout import typed_config
    from scout.maintainer import fetch
    from scout.maintainer.cli import configured_repos

    if not any(t in session_type for t in ("briefing", "consolidation")):
        return {}
    try:
        enabled = typed_config.load(scout_dir).get_list("connectors.enabled")
        repos = configured_repos(scout_dir) if "github" in enabled else []
        if not repos:
            return {}
        report = fetch.read_waiting(repos, now=now, public_only=True, deadline_s=MAINTAINER_DEADLINE_S)
    except Exception as exc:  # noqa: BLE001 - never block a session
        print(f"pre-session-data: the maintainer list failed ({type(exc).__name__})", file=sys.stderr)
        return {}
    return report.to_json(now, limit=MAINTAINER_ROWS) if report.repos else {}


def _graph(scout_dir: Path, reader: str | None) -> Any | None:
    """The labelled knowledge graph, or None for a reader that sees nothing, no KB, or any failure."""
    from scout.kb.read import load_graph

    who = reader if reader is not None else resolve_reader(None, os.environ)
    if not reads_any(who) or not (scout_dir / "knowledge-base").is_dir():
        return None
    try:
        return load_graph(scout_dir, who)
    except Exception:
        return None


_LOAD = object()  # `graph=` default: load it here


def _query(graph: Any | None, type_: str) -> list[dict[str, Any]]:
    if graph is None:
        return []
    try:
        return list(graph.query(type=type_))
    except Exception:
        return []


def get_personal_tasks(scout_dir: Path, reader: str | None = None, *, graph: Any = _LOAD) -> list[dict[str, Any]]:
    """Every task entity that isn't finished, labelled, from the engine's ``KnowledgeGraph``.

    Was the vault ``parser.py query --type task`` text, which needed a
    ``python3`` (and now ``scoutctl``) on PATH. Each row is the entity's
    frontmatter plus ``path`` and ``visibility``. Empty on any failure, and
    for a reader that sees nothing. ``graph`` is one already loaded (None: none).

    Finished tasks (a status in ``surface_rules.TERMINAL``) stay in the vault for good, so with them
    the list grew every week, until it pushed the useful parts out of the file.
    """
    from scout.action_items.surface_rules import finished

    rows = [task_row(entity) for entity in _query(_graph(scout_dir, reader) if graph is _LOAD else graph, "task")]
    out = [row for row in rows if not finished(row)]
    return sorted(out, key=lambda r: r["path"])


def task_row(entity: dict[str, Any]) -> dict[str, Any]:
    """One task entity of the graph as a ``personal_tasks`` row."""
    label = entity.get("_label") or {}
    row = {k: v for k, v in entity.items() if not str(k).startswith("_")}
    row["path"] = label.get("path", "")
    row["visibility"] = "normal" if label.get("visibility") == "normal" else "private"
    return row


_SLACK_CHANNEL_ID = re.compile(r"\b[CG][A-Z0-9]{8,}\b")
_SLACK_CHANNEL_NAME = re.compile(r"#[\w.-]+")
RED = "🔴"
# Session types that never report the user's own Linear activity, so the pre-fetch skips the call.
NO_LINEAR_SESSIONS = ("dreaming", "research", "respond")  # a respond run must land within minutes


def _channel(raw: object) -> dict[str, str] | None:
    """One ``slack_channels:`` entry as ``{"id", "name"}``: ``{id, name}`` or a string naming either."""
    if isinstance(raw, dict):
        cid, name = str(raw.get("id") or "").strip(), str(raw.get("name") or "").strip()
    else:
        text = str(raw or "")
        found_id, found_name = _SLACK_CHANNEL_ID.search(text), _SLACK_CHANNEL_NAME.search(text)
        cid = found_id.group(0) if found_id else ""
        name = found_name.group(0) if found_name else ""
    if name and not name.startswith("#"):
        name = f"#{name}"
    return {"id": cid, "name": name} if cid or name else None


def get_red_project_channels(scout_dir: Path, reader: str | None = None, *, graph: Any = _LOAD) -> list[dict[str, Any]]:
    """Every 🔴 project (by ``priority`` or ``status``) and the Slack channels it declares.

    The Slack connector's 🔴 Project Channel Poll reads each of these channels
    directly every briefing and consolidation. A 🔴 project with no
    ``slack_channels:`` is listed with no channels, so the check can say so.
    Empty on any failure, and for a reader that sees nothing. ``graph`` is one
    already loaded (None: none).
    """
    out: list[dict[str, Any]] = []
    for entity in _query(_graph(scout_dir, reader) if graph is _LOAD else graph, "project"):
        if RED not in f"{entity.get('priority') or ''} {entity.get('status') or ''}":
            continue
        label = entity.get("_label") or {}
        raw = entity.get("slack_channels") or []
        channels = [c for c in (_channel(r) for r in (raw if isinstance(raw, list) else [raw])) if c]
        path = label.get("path", "")
        out.append(
            {
                "project": str(entity.get("name") or Path(path).stem),
                "path": path,
                "visibility": "normal" if label.get("visibility") == "normal" else "private",
                "channels": channels,
            }
        )
    return sorted(out, key=lambda r: r["path"])


def get_daily_before(scout_dir: Path, day: date) -> tuple[list[str], list[str]]:
    """Today's 🪵 Run notes entries' first lines and the lines under ``### Your Linear Activity``,
    as they stand before the session. Empty when there is no file yet."""
    from scout.action_items.linear_delta import report_lines
    from scout.action_items.prefetched import run_note_entries, unfenced

    try:
        text = paths.action_items_daily_path(scout_dir, date=day).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], []
    lines = unfenced(text.splitlines())
    return [entry[0] for entry in run_note_entries(lines)], report_lines(lines) or []


# ----- driver -------------------------------------------------------------


def gather(
    session_type: str,
    *,
    scout_dir: Path | None = None,
    tz_name: str | None = None,
    now: datetime | None = None,
    notes_only: bool = False,
    graph: Any = _LOAD,
) -> SessionContext:
    """Collect all routine pre-session data into a :class:`SessionContext`.

    Side-effect heavy: walks the KB, runs git, runs gh twice, loads the
    labelled knowledge graph. Each upstream call is wrapped to never raise.

    ``notes_only`` asks neither GitHub nor Linear and leaves ``git_recent`` empty, for a run that isn't on the
    owner's computer (:mod:`scout.hosted.prepare`). ``graph`` is one already loaded (None: none).
    """
    target = scout_dir or paths.data_dir()
    # Explicit tz_name wins (invalid names fall back inside the resolver);
    # None means "the vault's configured zone" (#207).
    tz = scout_config.timezone_or_default(tz_name) if tz_name else scout_config.resolve_timezone(target)
    now_dt = now or datetime.now(tz=tz)
    generated_at = now_dt.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")

    reader = resolve_reader(None, os.environ)
    if reader == "owner":
        reader = "autonomous"  # the file is the next run's input, so it holds what a run may see
    full = reader in FULL_READERS
    kb_dates: dict[str, dict[str, str]] = {}
    labels: dict[str, str] = {}
    if reads_any(reader):
        dates = gather_kb_file_dates(
            target / "knowledge-base",
            scout_dir=target,
            cache_path=paths.cache_dir(target) / KB_DATES_CACHE_FILENAME,
        )
        labels = visibility_map(target, reader, ["knowledge-base/**"], who="pre-session-data")
        kb_dates = {
            rel: {"last_updated": when, "visibility": labels.get(rel, "private")}
            for rel, when in dates.items()
            if full or rel in labels  # a delegate: only the paths it may see
        }

    linear_rows: list[dict[str, Any]] | None = None
    linear_due: list[dict[str, Any]] | None = None
    linear_since, linear_truncated = "", False
    if not full:
        linear_status = "skipped"
    elif notes_only:
        linear_status = "skipped: notes only"
    elif any(t in session_type for t in NO_LINEAR_SESSIONS):
        linear_status = f"skipped: {session_type} session"
    else:
        linear = get_linear_own_activity(target, now_dt)
        linear_rows, linear_since, linear_truncated = linear.issues, linear.since, linear.truncated
        linear_due = linear.assigned_due
        linear_status = f"{linear.status}: {linear.error}" if linear.error else linear.status
    if graph is _LOAD:
        graph = _graph(target, reader)
    run_notes_before, linear_report_before = get_daily_before(target, now_dt.date()) if full else ([], [])
    past_due_source, past_due = get_past_due_tasks(target, now_dt.date()) if full else ("", [])
    project_rows, people = get_kb_sections(target, reader, labels, graph, now_dt.date())
    fact_check = fact_check_for(session_type, target, now_dt.date(), reader)
    delegate_changes = get_delegate_changes(target, now_dt.date()) if full else []
    telegram_pending = get_telegram_pending(target) if full else []
    # The digests' today is the vault's, whatever zone `now` came in (a naive `now` is taken as already local).
    today = (now_dt.astimezone(tz) if now_dt.tzinfo else now_dt).date()
    personal_tasks = get_personal_tasks(target, reader, graph=graph)

    return SessionContext(
        generated_at=generated_at,
        session_type=session_type,
        telegram_pending=telegram_pending,
        open_audit_patterns=get_open_audit_patterns(target, today) if full else {},
        surface_triggers=get_surface_triggers(personal_tasks, today),
        day_counts=get_day_counts(target, today) if full else {},
        git_recent=[] if notes_only else get_git_recent(target, reader=reader),
        kb_file_dates=kb_dates,
        pr_authored=[] if notes_only else get_pr_authored(),
        pr_review_requested=[] if notes_only else get_pr_review_requested(),
        maintainer_waiting=get_maintainer_waiting(target, session_type, now_dt.astimezone(tz))
        if full and not notes_only
        else {},
        personal_tasks=personal_tasks,
        linear_own_activity=linear_rows,
        linear_own_activity_since=linear_since,
        linear_own_activity_status=linear_status,
        linear_own_activity_truncated=linear_truncated,
        linear_assigned_due=linear_due,
        red_project_channels=get_red_project_channels(target, reader, graph=graph),
        run_notes_before=run_notes_before,
        linear_report_before=linear_report_before,
        past_due_tasks=past_due,
        past_due_source=past_due_source,
        project_knowledge=project_rows,
        people_context=people,
        undone_changes=get_undone_changes(target, reader) if full else {},
        lab=get_lab_section(target, reader, labels),
        graph_context=get_graph_context_section(target, reader, labels, graph, now_dt.date()),
        fact_check_targets=fact_check,
        delegate_changes=delegate_changes,
        unaccepted_research=get_unaccepted_research(target) if full else 0,
    )


def _owner_keys(scout_dir: Path) -> list[str]:
    """The vault owner's configured name, display name and email: how their person note is found."""
    try:
        user = scout_config.load_config(scout_dir).get("user") or {}
    except Exception:
        return []
    return [str(user.get(k) or "") for k in ("name", "display_name", "email")] if isinstance(user, dict) else []


def get_kb_sections(
    scout_dir: Path, reader: str, labels: dict[str, str], graph: Any | None, day: date
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(project_knowledge, people_context)``; each empty when it can't be built.

    A reader that sees nothing gets both empty. Only a full reader's people
    context looks at the daily file (it mixes in lines about private notes).
    """
    from scout.scripts import session_context_kb as kbs

    if not reads_any(reader):
        return {}, {}
    full = reader in FULL_READERS
    try:
        projects = kbs.project_knowledge(scout_dir, labels, full=full)
    except Exception:
        projects = {}
    try:
        items = kbs.items_text_for(scout_dir, day) if full else ""
        people = kbs.people_context(graph, day, items_text=items, owner_keys=_owner_keys(scout_dir))
    except Exception:
        people = {}
    return projects, people


def get_undone_changes(scout_dir: Path, reader: str) -> dict[str, Any] | None:
    """The undone changes for the session context; None when they can't be read, so a run asks for itself."""
    from scout.scripts import session_context_kb as kbs

    try:
        return kbs.undone_changes(scout_dir, reader)
    except Exception:
        return None


def get_lab_section(scout_dir: Path, reader: str, labels: dict[str, str]) -> dict[str, Any]:
    """The lab block for the session context; ``{}`` for a reader that sees nothing or when it can't be built."""
    from scout.scripts import session_context_kb as kbs

    if not reads_any(reader):
        return {}
    try:
        return kbs.lab_block(scout_dir, labels, full=reader in FULL_READERS)
    except Exception:
        return {}


def get_graph_context_section(
    scout_dir: Path, reader: str, labels: dict[str, str], graph: Any | None, day: date
) -> dict[str, Any]:
    """Optional Arm C graph context precompute; ``{}`` unless opted in or when the reader sees nothing."""
    from scout.scripts import session_context_kb as kbs

    if not reads_any(reader) or not kbs.should_precompute_graph_context(scout_dir):
        return {}
    full = reader in FULL_READERS
    try:
        hint = kbs.items_text_for(scout_dir, day) if full else ""
        return kbs.graph_context(scout_dir, labels, full=full, reader=reader, query_hint=hint, graph=graph)
    except Exception:
        return {}


def get_delegate_changes(scout_dir: Path, day: date) -> list[dict[str, Any]]:
    """Each change an agent's proposal made to ``day``'s daily file that still stands (applied, not reverted), and
    each proposal the owner accepted that day or the day before (``review: true``), from the signed inbox state.
    Empty with no inbox, or a state that doesn't verify: never a guess. Ids, paths and times, never agent text."""
    from scout import delegate_inbox
    from scout.delegate_batches import _landing, _path

    try:
        state = delegate_inbox.load_state(scout_dir)
    except Exception:  # noqa: BLE001 - no trusted state, no rows
        return []
    since = day - timedelta(days=1)
    rows: list[dict[str, Any]] = []
    for delegate, applied in sorted(state.applied.items()):
        for ulid, entry in sorted(applied.items()):
            row = {"delegate": delegate, "commit": entry.get("commit"), "ulid": ulid, "at": entry.get("at")}
            address = {k: entry.get(k) for k in ("op", "tag", "date")}
            if entry.get("outcome") == "applied" and entry.get("date") == day.isoformat():
                rows.append({**row, **address})
            elif entry.get("outcome") == "accepted" and _decided_on(scout_dir, entry.get("at")) in (since, day):
                landing = {"landing": _landing(entry), "path": _path(entry), "subject": entry.get("subject")}
                rows.append({**row, "review": True, **landing, "batch": entry.get("batch")})
    reviewed = sorted({str(r["path"]) for r in rows if r.get("path")})
    labels = visibility_map(scout_dir, "autonomous", reviewed, who="pre-session-data") if reviewed else {}
    for r in rows:
        if r.get("review"):
            r["visibility"] = labels.get(str(r["path"]), "private")
    return rows


def _decided_on(scout_dir: Path, at: object) -> date | None:
    """The vault's own day an inbox decision was made on, from its UTC stamp; None when it doesn't read as one."""
    try:
        when = datetime.fromisoformat(str(at))
        return when.astimezone(scout_config.resolve_timezone(scout_dir)).date() if when.tzinfo else None
    except Exception:  # noqa: BLE001 - a stamp that doesn't read names no day
        return None


def get_telegram_pending(scout_dir: Path, *, now: datetime | None = None) -> list[int]:
    """The ids of the inbound Telegram messages a scheduled run should answer, ascending: what
    ``scoutctl telegram pending --exclude-in-flight`` lists (pending, failed, and dispatched past
    ``DISPATCH_TIMEOUT``). A fresher dispatch belongs to a respond run that may be handling it now.

    Read unlocked, so a corrupt ledger reads as empty and is left in place for the tick. Never raises:
    any error gives ``[]``, and a run then sees no messages rather than failing its pre-session data.
    """
    try:
        from scout.telegram_inbound.ledger import Ledger

        return [m.message_id for m in Ledger(scout_dir).unanswered(now=now, exclude_in_flight=True)]
    except Exception:  # noqa: BLE001 - never block a session
        return []


def get_unaccepted_research(scout_dir: Path) -> int:
    """How many research notes from agents wait for the owner's review; 0 when they can't be counted."""
    try:
        from scout.research_review import waiting_paths

        return len(waiting_paths(scout_dir))
    except Exception:  # noqa: BLE001 - never block a session
        return 0


def get_past_due_tasks(scout_dir: Path, day: date) -> tuple[str, list[dict[str, Any]] | None]:
    """(the daily file's date, each past-due task's branch); see :mod:`scout.action_items.past_due`.
    ("", None) when it fails, so `action-items check-demotion` says it couldn't check."""
    from scout.action_items.past_due import past_due_tasks

    try:
        source, tasks = past_due_tasks(scout_dir, day)
    except Exception:
        return "", None
    return source or "", [t.to_json() for t in tasks]


def get_open_audit_patterns(scout_dir: Path, day: date) -> dict[str, Any] | None:
    """The mistake audit's Open patterns; see :mod:`scout.action_items.audit_digest`. None when it fails."""
    from scout.action_items.audit_digest import open_patterns

    try:
        return open_patterns(scout_dir, day)
    except Exception:
        return None


def get_surface_triggers(tasks: list[dict[str, Any]], day: date) -> dict[str, Any]:
    """The task entities' surface rules applied to ``day``; see :mod:`scout.action_items.surface_rules`.
    ``{}`` when it fails: the phase then reads each block itself."""
    from scout.action_items.surface_rules import surface_triggers

    try:
        return surface_triggers(tasks, day)
    except Exception:
        return {}


def get_day_counts(scout_dir: Path, day: date) -> dict[str, Any] | None:
    """Open rows and the day-planning counts; see :mod:`scout.action_items.day_counts`. None when it fails."""
    from scout.action_items.day_counts import day_counts

    try:
        return day_counts(scout_dir, day)
    except Exception:
        return None


def fact_check_for(session_type: str, scout_dir: Path, day: date, reader: str) -> list[dict[str, Any]] | None:
    """Only the dreaming run fact-checks: every other mode skips the history walk and the labels."""
    return get_fact_check_targets(scout_dir, day, reader) if "dreaming" in session_type else []


def get_fact_check_targets(scout_dir: Path, day: date, reader: str) -> list[dict[str, Any]] | None:
    """The dreaming fact-check pass's targets; see :mod:`scout.kb.fact_check`.
    None when it fails, so `kb check-fact-check` says it couldn't check."""
    from scout.kb.fact_check import fact_check_targets

    try:
        return [t.to_json() for t in fact_check_targets(scout_dir, day, reader)]
    except Exception:
        return None


def get_linear_own_activity(scout_dir: Path, now: datetime) -> OwnActivity:
    """The user's own Linear actions since the last run; see :mod:`scout.linear_activity`."""
    return fetch_own_activity(scout_dir, now=now)


def to_json(ctx: SessionContext) -> str:
    """The gathered context as JSON, within the size budget (``session_context_kb.fit_budget``)."""
    from scout.scripts.session_context_kb import fit_budget

    return json.dumps(fit_budget(asdict(ctx)), indent=2, default=str)


def write_context(ctx: SessionContext, output_path: Path) -> None:
    """Atomically write :func:`to_json`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        safe_write.atomic_write_text(output_path, to_json(ctx))


def run(session_type: str = "unknown", *, data_dir: Path | None = None) -> Path:
    """End-to-end: gather, write, return the output path."""
    target = data_dir or paths.data_dir()
    ctx = gather(session_type, scout_dir=target)
    output_path = paths.cache_dir(target) / OUTPUT_FILENAME
    write_context(ctx, output_path)
    return output_path


def main(session_type: str = "unknown") -> int:
    try:
        output_path = run(session_type)
    except Exception:
        return 0  # never block a session
    print(f"Pre-session data written to {output_path} ({session_type})")
    return 0


__all__ = [
    "DEFAULT_GIT_LOG_LOOKBACK",
    "DEFAULT_TZ",
    "KB_DATES_CACHE_FILENAME",
    "KB_HEAD_SCAN_LINES",
    "OUTPUT_FILENAME",
    "PR_LIST_LIMIT",
    "REVIEW_REQUEST_LIMIT",
    "SessionContext",
    "extract_last_updated",
    "gather",
    "gather_kb_file_dates",
    "get_daily_before",
    "get_day_counts",
    "fact_check_for",
    "get_fact_check_targets",
    "get_git_recent",
    "get_kb_sections",
    "get_linear_own_activity",
    "get_open_audit_patterns",
    "get_past_due_tasks",
    "get_personal_tasks",
    "get_pr_authored",
    "get_maintainer_waiting",
    "get_pr_review_requested",
    "get_red_project_channels",
    "get_surface_triggers",
    "get_telegram_pending",
    "get_unaccepted_research",
    "main",
    "run",
    "task_row",
    "to_json",
    "write_context",
]


_ = Iterable  # forward-compat re-export
