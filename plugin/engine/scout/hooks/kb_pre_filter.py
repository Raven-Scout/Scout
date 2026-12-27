"""UserPromptSubmit hook — pre-session KB staleness scorer.

Started as a port of ~/Scout/hooks/kb-pre-filter.sh:
  - Walks $SCOUT_DATA_DIR/knowledge-base/ and meetings/ (#217), classifying each *.md file
    as STALE / NO_DATE / FRESH against a per-file freshness budget. The date
    comes from the frontmatter `last_updated:` key, else the prose
    "Last updated" line, read in any zone a run writes (#201).
  - Writes $SCOUT_DATA_DIR/.scout-cache/kb-filter.md so the SCOUT skill
    can read this cache instead of re-scanning the filesystem.
  - Exits 0 even on partial failure (single bad file doesn't block the session).

Discovery exclusions are layered to match the bash:
  - find-level: */ontology/*, *archive*, */personal/*
  - per-file basename skip: review-queue.md, archived.md, *-archive*,
    *-draft*, *-prompt*
  - per-file rel-path skip: */people/*.md (entity files)
  - per-item record folders: knowledge-base/{scout-mistake-audit,
    research-queue,session-log,kg-audits,review-queue}/ (#201), under
    knowledge-base/ only
  - a meeting's dated session files: meetings/<slug>/YYYY-MM-DD[-_. …].md,
    but never its home file meetings/<slug>/<slug>.md

What kb-filter.md lists stays bounded as a vault grows, since a run reads it whole:
dated source notes (knowledge-base/sources/<month>/…) are counted, not listed, and
each list past its cap keeps what matters most and says how many it left out, per
folder. :func:`score` still returns every file.

Privacy labels (#453, spec §6.3): the scan is made as the reader the
environment names (``resolve_reader(None, os.environ)``): ``owner`` in an
interactive session, ``autonomous`` in a scheduled run. Both get the same list
(agents' notes are never ranked), and each listed file carries its engine label: a private one is written as
``- [private] <path>``. A reader that sees nothing (``agent:*``) gets empty
lists. A file the classifier didn't label is marked private (fail closed).

Hooks must NEVER raise — main() catches all exceptions and returns 0.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scout import error_log, paths, safe_write
from scout.config import resolve_timezone
from scout.events import Event, now_iso
from scout.ids import new_ulid
from scout.kb.frontmatter import frontmatter_block
from scout.kb.privacy import FULL_READERS, under_from_agents
from scout.kb.read import visibility_map
from scout.kb.reader import resolve_reader


def _boundary_zone() -> ZoneInfo:
    """Configured zone for freshness math (was hardcoded ET; #207).

    The bash original used the system TZ implicitly when parsing wall-clock
    dates with `date -j -f ... +%s`, then subtracted UTC-epoch seconds. We
    replicate the UTC-epoch arithmetic to stay correct across DST — but the
    zone is now the configured one, resolved per run.
    """
    return resolve_timezone()


# Per-filename freshness budget (in hours). Bash lines 33-37.
FRESHNESS_OVERRIDES: dict[str, int] = {
    "linear-issues.md": 6,
    "knowledge-base.md": 336,
    "people.md": 168,
    "channels.md": 336,
    "meetings.md": 336,
    "ai-costs.md": 168,
    "ai-landscape.md": 168,
}

# Priority emoji → freshness budget (in hours). Bash lines 43-46.
PRIORITY_FRESHNESS: dict[str, int] = {
    "🔴": 72,
    "🟡": 168,
    "🟢": 336,
}

# Default freshness budget for project files with no priority frontmatter.
DEFAULT_FRESHNESS_HOURS = 168

# Per-file basename skip rules. Bash line 90.
SKIP_BASENAMES: tuple[str, ...] = ("review-queue.md", "archived.md")
SKIP_BASENAME_GLOBS: tuple[str, ...] = ("*-archive*", "*-draft*", "*-prompt*")

# Find-level path exclusions. Bash lines 128-130.
SKIP_PATH_FRAGMENTS: tuple[str, ...] = ("/ontology/", "archive", "/personal/")

# knowledge-base/ folders of per-item records: mistake-audit entries, research
# and review queue items, session logs, KG audit reports. Each record has its
# own lifecycle (a `status:`, a creation `date:`), not a freshness budget, and
# together they buried the real KB documents in the NO DATE list (#201).
SKIP_KB_SUBDIRS: frozenset[str] = frozenset(
    {"scout-mistake-audit", "research-queue", "session-log", "kg-audits", "review-queue", "from-agents"}
)

# The vault's content roots, walked in this order. meetings/ holds the home
# file of every recurring meeting, which SKILL.md treats as canonical (#217).
KB_ROOTS: tuple[str, ...] = ("knowledge-base", "meetings")

# A meeting's dated session file (`meetings/<slug>/YYYY-MM-DD.md`, or with a
# suffix after `-`, `_`, `.` or a space): a per-meeting record that moves through prep → notes → synthesis,
# not a document with a freshness budget. Same reasoning as SKIP_KB_SUBDIRS.
_MEETING_SESSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[-_. ].*)?\.md$")

# The folder of source notes: one file per meeting, doc or thread, written once and
# never refreshed, so each is past its budget for good a week after it is written.
_SOURCES = ("knowledge-base", "sources")

# How many files each list of kb-filter.md names. A run reads the file whole, and a
# Read is cut at about 25k tokens: without a cap, a vault a few years old hid all but
# the first folders of the alphabet.
MAX_STALE = 150
MAX_NO_DATE = 100
MAX_FRESH = 50
# How many folders the line about the files left out names.
_FOLDERS_NAMED = 10

# How many lines to scan from the file head for the prose date line and the
# priority marker. Bash uses head -25.
HEAD_SCAN_LINES = 25

# How far classify() reads, so a `last_updated:` key at the bottom of a long
# frontmatter block is still found (#230). The prose and priority scans stay
# within HEAD_SCAN_LINES.
FRONTMATTER_SCAN_LINES = 200

# Zone abbreviations a run may append to a prose date, mapped to the zone they
# name. Anything else after the time is ignored and the configured zone
# applies. Left out on purpose: IST (India / Ireland) is ambiguous; CST is read
# as US Central, Scout's default region.
TZ_ABBREVIATIONS: dict[str, str] = {
    **dict.fromkeys(("ET", "EST", "EDT"), "America/New_York"),
    **dict.fromkeys(("CT", "CST", "CDT"), "America/Chicago"),
    **dict.fromkeys(("MT", "MST", "MDT"), "America/Denver"),
    **dict.fromkeys(("PT", "PST", "PDT"), "America/Los_Angeles"),
    **dict.fromkeys(("UTC", "GMT"), "UTC"),
    **dict.fromkeys(("CET", "CEST"), "Europe/Berlin"),
    **dict.fromkeys(("WET", "WEST"), "Europe/Lisbon"),
    **dict.fromkeys(("EET", "EEST"), "Europe/Athens"),
    "BST": "Europe/London",
    "JST": "Asia/Tokyo",
    **dict.fromkeys(("AEST", "AEDT"), "Australia/Sydney"),
}

# A full ISO 8601 timestamp anywhere in the text (`2026-08-12T10:20:00+02:00`).
_ISO_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")

# A date, then optionally a time and a zone abbreviation, found anywhere in the
# text, so a leading weekday or a trailing note can't defeat it. The time takes
# `~` (approximate) and an `x` last digit (`9:3x`), which runs write. The
# meridiem is matched before the zone, so `PM` is never read as one.
_DATE_RE = re.compile(
    r"(?:(?P<iso>\d{4}-\d{2}-\d{2})"
    r"|(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4}))"
    r"(?:(?:\s+|,\s*)(?:at\s+)?~?(?P<hour>\d{1,2}):(?P<minute>\d[\dxX])(?::\d{2})?"
    r"(?:\s*(?P<meridiem>[AaPp])\.?[Mm]\.?\b)?)?"
    r"(?:\s+(?P<zone>[A-Z]{2,4})\b)?"
)

_FRONTMATTER_KEY_RE = re.compile(r"^(last_updated|last_verified):\s*(.*)$")

# The frontmatter `priority:` key, and the older prose marker a file without it
# may carry in its head (`Priority: 🔴`, `**Priority:** 🔴`, `> **Priority:** 🔴`,
# `- **Priority:** 🔴`).
# Both anchored at the start of the line (#240).
_PRIORITY_KEY_RE = re.compile(r"^priority:\s*(.*)$", re.IGNORECASE)
_PRIORITY_PROSE_RE = re.compile(r"^\s*(?:>\s*)?(?:[-*]\s+)?(?:\*\*)?priority(?:\*\*)?:(?:\*\*)?\s*(.*)$", re.IGNORECASE)


# -- helpers -----------------------------------------------------------------


def _read_head(path: Path, n: int = HEAD_SCAN_LINES) -> list[str]:
    """Read up to n lines from path. Returns [] on any read error."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            head: list[str] = []
            for i, line in enumerate(f):
                if i >= n:
                    break
                head.append(line.rstrip("\n"))
            return head
    except OSError:
        return []


# -- public API --------------------------------------------------------------


def _priority_hours(value: str) -> int:
    """The budget a priority value's emoji names, else the default."""
    for emoji, hours in PRIORITY_FRESHNESS.items():
        if emoji in value:
            return hours
    return DEFAULT_FRESHNESS_HOURS


def freshness_hours_for(path: Path, *, lines: list[str] | None = None) -> int:
    """Compute the freshness budget (hours) for a KB file.

    Special-cased basenames take precedence. Otherwise the frontmatter
    `priority:` key sets it by emoji (🔴 / 🟡 / 🟢), read from the whole
    frontmatter block (#230); a file without the key falls back to a prose
    marker (`**Priority:** 🔴`) in the first HEAD_SCAN_LINES lines. Both are
    matched at the start of a line, so a comment, value or table cell that
    merely mentions `priority:` never shadows the real key (#240).

    Optional `lines` parameter: when provided (pre-read by the caller), skips
    the internal _read_head call. Pass `lines` from classify() to avoid reading
    the file twice per classify (#78).
    """
    name = path.name
    if name in FRESHNESS_OVERRIDES:
        return FRESHNESS_OVERRIDES[name]

    head = lines if lines is not None else _read_head(path, n=FRONTMATTER_SCAN_LINES)
    block = frontmatter_block(head, require_close=False)
    body_start = 0
    if block is not None:
        for line in block:
            m = _PRIORITY_KEY_RE.match(line)
            if m:
                return _priority_hours(re.sub(r"\s+#.*$", "", m.group(1)))
        body_start = len(block) + 2
    for line in head[body_start:HEAD_SCAN_LINES]:
        m = _PRIORITY_PROSE_RE.match(line)
        if m:
            return _priority_hours(m.group(1))
    return DEFAULT_FRESHNESS_HOURS


def extract_date_string(path: Path, *, lines: list[str] | None = None) -> str:
    """Extract the cleaned date string from a "Last Updated" / "Last Verified" line.

    Bash lines 99-106 — heavy sed cleanup. Replicates:
      1. head -25 | grep -i 'last updated\\|last verified' | head -1
      2. strip ** markers
      3. strip everything up through the first ':' followed by space
      4. strip '. Source...' / '. Verified...' (case-insensitive)
      5. strip ' (...' parentheticals
      6. trim whitespace

    Optional `lines` parameter: when provided (pre-read by the caller), skips
    the internal _read_head call. Pass `lines` from classify() to avoid reading
    the file twice per classify (#78).
    """
    return _prose_date_line(lines if lines is not None else _read_head(path))


def _prose_date_line(head: list[str]) -> str:
    """The cleaned date text from the first "Last updated" / "Last verified" line in ``head``."""
    line = ""
    for raw in head:
        # Single space (not \s+) for strict bash parity — bash uses literal " ".
        if re.search(r"last updated|last verified", raw, re.IGNORECASE):
            line = raw
            break
    if not line:
        return ""

    # 1. Strip bold markers
    line = line.replace("**", "")
    # 2. Strip everything through the first ':' followed by space (label prefix).
    #    Bash: sed 's/^[^:]*: *//'
    m = re.match(r"^[^:]*:\s*(.*)$", line)
    if m:
        line = m.group(1)
    # 3. Strip ". Source..." / ". Verified..." (case-insensitive)
    line = re.sub(r"\.\s*Source.*$", "", line, flags=re.IGNORECASE)
    line = re.sub(r"\.\s*Verified.*$", "", line, flags=re.IGNORECASE)
    # 4. Strip " (...)" parenthetical (and anything after)
    line = re.sub(r"\s*\(.*$", "", line)
    return line.strip()


def _month_day_year(mon: str, day: str, year: str) -> datetime | None:
    # %B takes "September", %b takes "Sep"; mon[:3] also covers "Sept".
    for text, fmt in ((mon, "%B"), (mon, "%b"), (mon[:3], "%b")):
        try:
            return datetime.strptime(f"{text} {day} {year}", f"{fmt} %d %Y")
        except ValueError:
            continue
    return None


def parse_date(s: str, tz: ZoneInfo | None = None) -> datetime | None:
    """Find the first date in ``s`` and return it zone-aware, or None.

    Reads the renderings runs actually write (#201): an ISO 8601 timestamp
    with its offset; or a date (``2026-08-12`` / ``August 12, 2026``) with an
    optional time (``~9:30 PM``, ``09:3x``) and zone abbreviation (``CEST``,
    ``ET``). A known abbreviation sets the zone; otherwise the wall-clock time
    is read in ``tz`` (default: the configured zone). An impossible time is
    dropped and the date kept. Callers in a loop should resolve the zone once
    and pass it in.
    """
    if not s:
        return None
    text = s.replace("**", "")
    zone = tz or _boundary_zone()

    m = _ISO_TIMESTAMP_RE.search(text)
    if m:
        try:
            parsed = datetime.fromisoformat(m.group(0))
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=zone)

    for m in _DATE_RE.finditer(text):
        if m.group("iso"):
            try:
                day = datetime.fromisoformat(m.group("iso"))
            except ValueError:
                continue
        else:
            found = _month_day_year(m.group("mon"), m.group("day"), m.group("year"))
            if found is None:
                continue
            day = found
        named = TZ_ABBREVIATIONS.get(m.group("zone") or "")
        when_zone = ZoneInfo(named) if named else zone
        if m.group("hour") is None:
            return day.replace(tzinfo=when_zone)
        hour = int(m.group("hour"))
        minute = int(m.group("minute").lower().replace("x", "0"))
        meridiem = (m.group("meridiem") or "").lower()
        if meridiem and 1 <= hour <= 12:
            hour = hour % 12 + (12 if meridiem == "p" else 0)
        if hour > 23 or minute > 59:
            return day.replace(tzinfo=when_zone)
        return day.replace(hour=hour, minute=minute, tzinfo=when_zone)
    return None


def _frontmatter_value(lines: list[str]) -> str:
    """The ``last_updated:`` value from the YAML frontmatter, else ``last_verified:``, else ""."""
    found: dict[str, str] = {}
    for line in frontmatter_block(lines, require_close=False) or []:
        m = _FRONTMATTER_KEY_RE.match(line)
        if m and m.group(1) not in found:
            # Drop a YAML comment (` # …`) and surrounding quotes.
            value = re.sub(r"\s+#.*$", "", m.group(2)).strip().strip("\"'")
            found[m.group(1)] = value
    return found.get("last_updated") or found.get("last_verified") or ""


def resolve_date(lines: list[str], tz: ZoneInfo) -> tuple[datetime | None, str, str]:
    """Return ``(when, source, raw)`` for a KB file's head lines.

    ``source`` is ``"property"`` for the frontmatter ``last_updated:`` (or
    ``last_verified:``) key that kb-management.md asks every file to carry,
    ``"prose"`` for the older ``**Last updated:** …`` line, or ``"none"``. The
    property wins; an unreadable property falls back to the prose line.
    """
    value = _frontmatter_value(lines)
    if value:
        when = parse_date(value, tz=tz)
        if when is not None:
            return when, "property", value
    prose = _prose_date_line(lines[:HEAD_SCAN_LINES])
    if prose:
        when = parse_date(prose, tz=tz)
        if when is not None:
            return when, "prose", prose
    return None, "none", prose or value


def discover_kb_files(scout_dir: Path) -> list[Path]:
    """Walk every root in KB_ROOTS and return the sorted list of *.md files to evaluate.

    Replicates bash find filters + per-file skip rules. Output is sorted
    alphabetically by full path (matches `find ... | sort` in bash line 131).
    A root that does not exist is skipped.
    """
    candidates: list[Path] = []
    for root_name in KB_ROOTS:
        root = scout_dir / root_name
        if not root.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
            for fname in filenames:
                if not fname.endswith(".md"):
                    continue
                p = Path(dirpath) / fname
                if p.is_file() and _ranked(p.relative_to(scout_dir).as_posix()):
                    candidates.append(p)

    candidates.sort()
    return candidates


def _ranked(rel_posix: str) -> bool:
    """Whether a file under one of KB_ROOTS gets a freshness ranking."""
    # Find-level exclusions: */ontology/*, *archive*, */personal/*
    if "/ontology/" in rel_posix or "archive" in rel_posix or "/personal/" in rel_posix:
        return False
    parts = rel_posix.split("/")
    name = parts[-1]
    # Per-file basename exact-match and glob skips
    if name in SKIP_BASENAMES or any(fnmatch.fnmatchcase(name, g) for g in SKIP_BASENAME_GLOBS):
        return False
    # */people/*.md are entity files; top-level people.md is allowed because
    # there's no subdir segment.
    if "/people/" in rel_posix:
        return False
    # Per-item record folders directly under knowledge-base/.
    if (
        parts[0] == "knowledge-base"
        and len(parts) > 2
        and (parts[1] in SKIP_KB_SUBDIRS or under_from_agents(rel_posix))
    ):
        return False
    # A meeting's dated session files; a home file named for a dated slug still ranks.
    is_home = len(parts) > 2 and name == f"{parts[-2]}.md"
    return not (parts[0] == "meetings" and len(parts) > 2 and not is_home and _MEETING_SESSION_RE.match(name))


def classify(path: Path, now: datetime, scout_dir: Path, tz: ZoneInfo | None = None) -> tuple[str, dict[str, Any]]:
    """Classify a single file as STALE / FRESH / NO_DATE.

    Returns (label, details). For STALE/FRESH, details has age_hours,
    budget_hours, datestr, rel. For NO_DATE, details has rel only.

    Reads the file head once and passes the result to both extract_date_string
    and freshness_hours_for to avoid opening the file twice per classify (#78).
    """
    rel = path.relative_to(scout_dir).as_posix()
    # Read once, far enough for long frontmatter (#230); share with both
    # helpers to avoid double I/O (#78).
    head_lines = _read_head(path, n=FRONTMATTER_SCAN_LINES)
    zone = tz or _boundary_zone()
    parsed, source, datestr = resolve_date(head_lines, zone)
    if parsed is None:
        return ("NO_DATE", {"rel": rel})

    # Bash interpreted the wall-clock date in the system zone via `date -j -f`
    # then subtracted UTC-epoch seconds. We do the same in the configured zone:
    # parse_date returns a zone-aware datetime; attach the zone to `now` if
    # naive, then subtract via .timestamp() to get UTC-elapsed seconds (NOT
    # wall-clock seconds — same-zone aware subtraction in Python returns
    # wall-clock delta, which drifts 1h across DST boundaries).
    now_aware = now if now.tzinfo is not None else now.replace(tzinfo=zone)
    age_seconds = now_aware.timestamp() - parsed.timestamp()
    age_hours = int(age_seconds // 3600)
    budget = freshness_hours_for(path, lines=head_lines)

    label = "STALE" if age_hours > budget else "FRESH"
    return (
        label,
        {
            "rel": rel,
            "age_hours": age_hours,
            "budget_hours": budget,
            "datestr": datestr,
            "source": source,
        },
    )


def _count_sources(entries: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"property": 0, "prose": 0}
    for entry in entries:
        source = entry.get("source", "prose")
        counts[source] = counts.get(source, 0) + 1
    return counts


_PRIVATE_MARK = "[private] "


def _mark(entry: dict[str, Any]) -> str:
    """``[private] `` for an entry labelled anything but normal.

    ``run`` labels every entry, a file the classifier missed as private; an
    entry with no ``visibility`` key (a caller building its own) is unmarked.
    """
    return "" if entry.get("visibility", "normal") == "normal" else _PRIVATE_MARK


def stale_line(entry: dict[str, Any]) -> str:
    return (
        f"- {_mark(entry)}**{entry['rel']}** — {entry['age_hours']}h old "
        f"(standard: {entry['budget_hours']}h) — last: {entry['datestr']}"
    )


def undated_line(entry: dict[str, Any]) -> str:
    return f"- {_mark(entry)}{entry['rel']}"


def fresh_line(entry: dict[str, Any]) -> str:
    return f"- {_mark(entry)}{entry['rel']} ({entry['age_hours']}h old)"


def _is_source_note(rel: str) -> bool:
    """A note in a subfolder of knowledge-base/sources/; an index page directly in it still ranks."""
    parts = rel.split("/")
    return len(parts) > 3 and tuple(parts[:2]) == _SOURCES


def _split_sources(entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """``entries`` without the dated source notes, and how many of those there were."""
    kept = [entry for entry in entries if not _is_source_note(entry["rel"])]
    return kept, len(entries) - len(kept)


def _need(entry: dict[str, Any]) -> tuple[bool, int, int, str]:
    """Sort key for STALE: front pages (a root's own page, or the one named for its folder) before the notes
    behind them, then the shortest budget (the live and 🔴 pages), then the longest past it."""
    parts = entry["rel"].split("/")
    front = len(parts) == 2 or parts[-1] == f"{parts[-2]}.md"
    budget = entry["budget_hours"]
    return not front, budget, budget - entry["age_hours"], entry["rel"]


def _folder(entry: dict[str, Any]) -> str:
    """The folder a left-out file is counted under. A private file's stops at the vault's own folders
    (``knowledge-base/projects/``, ``meetings/``): the one below can carry the private name."""
    parts = entry["rel"].split("/")[:-1]
    depth = 3 if not _mark(entry) else 2 if parts[0] == "knowledge-base" else 1
    return "/".join(parts[:depth]) + "/"


def _left_out_line(entries: list[dict[str, Any]]) -> str:
    """``- … and N more: folder/ (n), …``, the fullest folders first, and the command that lists them."""
    by_folder = Counter(map(_folder, entries))
    ranked = sorted(by_folder.items(), key=lambda item: (-item[1], item[0]))
    named = ", ".join(f"{folder} ({n})" for folder, n in ranked[:_FOLDERS_NAMED])
    if len(ranked) > _FOLDERS_NAMED:
        named += f", {len(ranked) - _FOLDERS_NAMED} more folders"
    return f"- … and {len(entries)} more: {named}. List a folder with `scripts/scoutctl kb files --glob '<folder>/**'`"


def _listed(entries: list[dict[str, Any]], cap: int, line: Callable[[dict[str, Any]], str]) -> list[str]:
    """One line per entry, at most ``cap`` of them, then one line for the rest."""
    lines = [line(entry) for entry in entries[:cap]]
    if len(entries) > cap:
        lines.append(_left_out_line(entries[cap:]))
    return lines


def render_output(
    stale: list[dict[str, Any]],
    no_date: list[dict[str, Any]],
    fresh: list[dict[str, Any]],
    *,
    session_type: str,
    now_et: str,
    roots: list[str] | None = None,
    source_notes: int = 0,
) -> str:
    """Render the kb-filter.md content. Mirrors bash lines 134-164.

    Adds two lines the bash never had (#201): a warning when no file has a
    readable date, so a staleness check that read nothing can't look like a
    healthy KB, and where the dates came from, so the prose fallback is
    visible as files move to the ``last_updated:`` property. With ``roots``,
    it also says how many files were scanned across which roots, so a
    narrowed population shows in the report (#217).

    Each list names at most :data:`MAX_STALE`, :data:`MAX_NO_DATE` or :data:`MAX_FRESH`
    files; the counts at the end are of all of them. ``source_notes`` is how many dated
    source notes the caller left out of the lists.
    """
    lines: list[str] = [f"# KB Pre-Filter — {now_et} ({session_type})", ""]
    dated = stale + fresh
    if no_date and not dated:
        lines.append(
            f"> ⚠ None of the {len(no_date)} KB files has a readable date — the staleness check did not run. "
            "Give each file a `last_updated:` frontmatter key in ISO 8601 with an offset "
            "(e.g. `2026-08-12T10:20:00+02:00`)."
        )
        lines.append("")

    if stale:
        lines.append("## STALE — Need reading/audit")
        if len(stale) > MAX_STALE:  # a list that fits keeps the order it came in
            stale = sorted(stale, key=_need)
        lines += _listed(stale, MAX_STALE, stale_line)
        lines.append("")

    if no_date:
        lines.append("## NO DATE — Need checking")
        lines += _listed(no_date, MAX_NO_DATE, undated_line)
        lines.append("")

    # FRESH section is always written, even when empty (bash line 156 has no guard).
    lines.append("## FRESH — Skip unless feedback signals")
    lines += _listed(fresh, MAX_FRESH, fresh_line)

    lines.append("")
    lines.append("---")
    lines.append(f"Stale: {len(stale)} | No date: {len(no_date)} | Fresh: {len(fresh)}")
    if roots is not None:
        total = len(stale) + len(no_date) + len(fresh) + source_notes
        lines.append(f"Scanned: {total} files across {', '.join(f'{r}/' for r in roots)}")
    if source_notes:
        lines.append(f"Not ranked: {source_notes} dated source notes under {'/'.join(_SOURCES)}/ (written once)")
    if dated:
        by = _count_sources(dated)
        lines.append(f"Dates read from: {by['property']} last_updated property, {by['prose']} prose line")
    # Trailing newline to match bash `echo` semantics.
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Scores:
    """Each scanned file by its list: the details :func:`classify` gives, plus ``visibility``."""

    stale: list[dict[str, Any]]
    no_date: list[dict[str, Any]]
    fresh: list[dict[str, Any]]
    roots: list[str]
    at: str  # when, in the configured zone


def score(*, now: datetime | None = None) -> Scores:
    """Score the KB of ``paths.data_dir()`` for the reader the environment names."""
    scout_dir = paths.data_dir()
    # Resolve the configured zone ONCE per run and thread it through — the
    # classify loop would otherwise re-read the config per KB file.
    zone = _boundary_zone()
    if now is None:
        now = datetime.now(zone)

    reader = resolve_reader(None, os.environ)
    files = discover_kb_files(scout_dir) if reader in FULL_READERS else []
    labels = visibility_map(scout_dir, reader, [f"{r}/**" for r in KB_ROOTS], who="kb-pre-filter") if files else {}
    roots = [r for r in KB_ROOTS if (scout_dir / r).is_dir()]
    stale: list[dict[str, Any]] = []
    no_date: list[dict[str, Any]] = []
    fresh: list[dict[str, Any]] = []

    for f in files:
        try:
            label, details = classify(f, now, scout_dir, tz=zone)
        except Exception:
            # One bad file must not block the rest. Treat as NO_DATE.
            error_log.record("hook:kb-pre-filter:classify", vault=scout_dir)
            label = "NO_DATE"
            details = {"rel": f.relative_to(scout_dir).as_posix()}
        details["visibility"] = labels.get(details["rel"], "private")
        if label == "STALE":
            stale.append(details)
        elif label == "FRESH":
            fresh.append(details)
        else:
            no_date.append(details)
    return Scores(stale, no_date, fresh, roots, now.strftime("%Y-%m-%d %H:%M %Z"))


def run(
    session_type: str = "dreaming",
    *,
    now: datetime | None = None,
) -> Event | None:
    """Score the KB and write .scout-cache/kb-filter.md.

    Returns:
        Event in all paths where the KB dir exists (including empty KB).
        None when knowledge-base/ does not exist (truly unrecoverable input).
    """
    scout_dir = paths.data_dir()
    if not (scout_dir / "knowledge-base").is_dir():
        return None
    found = score(now=now)
    (stale, n_stale), (no_date, n_undated), (fresh, n_fresh) = map(
        _split_sources, (found.stale, found.no_date, found.fresh)
    )
    source_notes = n_stale + n_undated + n_fresh
    content = render_output(
        stale,
        no_date,
        fresh,
        session_type=session_type,
        now_et=found.at,
        roots=found.roots,
        source_notes=source_notes,
    )
    cache_dir = scout_dir / ".scout-cache"
    out_path = cache_dir / "kb-filter.md"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        # "replace": a file name on Linux need not be UTF-8, and one must not cost the whole list.
        safe_write.atomic_write_bytes(out_path, content.encode("utf-8", "replace"))
    except OSError:
        # Best-effort — never raise from a hook.
        pass

    payload = {
        "stale": len(stale),
        "no_date": len(no_date),
        "fresh": len(fresh),
        "source_notes": source_notes,
        "scanned": len(stale) + len(no_date) + len(fresh) + source_notes,
        "roots": found.roots,
        "dated_by": _count_sources(stale + fresh),
        "session_type": session_type,
        "output_path": str(out_path),
    }
    return Event(
        id=new_ulid(),
        ts=now_iso(),
        kind="kb_pre_filter.scored",
        source="hook:kb-pre-filter",
        payload=payload,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: scoutctl hook kb-pre-filter [session-type].

    Always returns 0 — hooks must NEVER block a session.
    """
    args = argv if argv is not None else sys.argv[1:]
    session_type = args[0] if args else "dreaming"
    try:
        event = run(session_type=session_type)
        if event is not None:
            payload = event.payload
            print(
                f"KB pre-filter written to {payload['output_path']} "
                f"({payload['stale']} stale, {payload['fresh']} fresh, "
                f"{payload['no_date']} undated)"
            )
    except Exception:  # hooks must never break a session
        error_log.record("hook:kb-pre-filter")
    return 0
