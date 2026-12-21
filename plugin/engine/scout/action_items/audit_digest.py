"""The mistake audit's Open patterns, as a small digest for the session context (#931 part 2).

The action-items phase's *Critical Blocks Check* used to tell every briefing and consolidation to read
the whole mistake audit (hundreds of KB in a mature vault) to find the patterns still **Open**. This
module does that reading: it lists each Open pattern with its number, title, how long it has been open
and the fix it names, newest-stuck first, and stops at :data:`MAX_PATTERNS`. Which of them carries a
blocker the owner must act on stays the run's judgment.

The audit is free-form markdown that runs write, so the reading is forgiving:

- a pattern is a heading ``Pattern #N`` (any depth, ``#`` optional before the number) and everything
  under it down to the next heading at its depth or above; a per-pattern file
  ``knowledge-base/scout-mistake-audit/pattern-N-*.md`` (the sharded layout) replaces the main file's
  section for that number;
- its status is the first ``Status:`` line in its section (a list item, bold or not, a frontmatter
  ``status:`` or a two-column table row), else its row in the summary table (a table whose first
  column is headed ``Pattern`` or ``#`` and one column ``Status``), else an ``[OPEN]``-style tag in
  its heading;
- Open means a status that starts with "open" or "reopened" once leading emoji and markup are gone;
- ``since`` is the latest ``[regression YYYY-MM-DD]`` date when the pattern regressed, else the earliest
  date its section or row names; dates after today are ignored.

Never raises: a missing audit is ``status: "missing"``, anything unreadable says why, and the phase
then reads the audit itself.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import layout

# The audit's layout v1 paths. open_patterns reads the vault's own (scout/records/ on layout v2).
AUDIT_FILE = layout.legacy_rel("mistake_audit")
AUDIT_DIR = layout.legacy_rel("mistake_audit_dir")
MAX_PATTERNS = 25  # Open patterns listed; `total` counts them all
TITLE_MAX = 100
FIX_MAX = 200
MAX_AUDIT_BYTES = 16 * 1024 * 1024  # a file this big is not an audit a run wrote: say so, don't parse it

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t#]*$")
_PATTERN_HEADING = re.compile(r"^(?:\*\*|__)?[ \t]*Pattern[ \t]+#?(\d+)\b(.*)$", re.I)
_PATTERN_FILE = re.compile(r"^pattern-(\d+)(?:-.*)?$")
_LEAD_SEP = re.compile(r"^[ \t]*(?:\*\*|__)?[ \t]*[:—–.\-][ \t]*")
_FENCE = re.compile(r"^[ \t]*(```|~~~)")
_MARKUP = re.compile(r"\*\*|__|`")
_WIKILINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_LABEL = r"(?:[-*+][ \t]+)?(?:\*\*|__)?[ \t]*{name}[ \t]*(?:\*\*|__)?[ \t]*[:—–][ \t]*(?:\*\*|__)?[ \t]*(.+?)[ \t]*$"
_STATUS_LINE = re.compile(r"^[ \t]*" + _LABEL.format(name="Status"), re.I)
_STATUS_CELL = re.compile(r"^[ \t]*\|[ \t]*(?:\*\*|__)?Status(?:\*\*|__)?[ \t]*\|[ \t]*([^|]+?)[ \t]*\|", re.I)
_OCCURRENCES_LINE = re.compile(r"^[ \t]*" + _LABEL.format(name=r"Occurrences?"), re.I)
_FIX_LINE = re.compile(
    r"^[ \t]*"
    + _LABEL.format(name=r"(?:Fix needed|Fix|Action needed|Needed from [\w .'-]+|Blocked on|Blocker|Next step|Ask)"),
    re.I,
)
_HEADING_STATUS = re.compile(r"[\[(][ \t]*(open|reopened|fixed|resolved|closed|monitoring)\b[^\])]*[\])]", re.I)
_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_REGRESSION_DATE = re.compile(r"regress\w*[^\]\n]{0,40}?\b(20\d{2}-\d{2}-\d{2})\b", re.I)
_OPEN = re.compile(r"^(?:re-?)?open(?:ed)?\b")
_INT = re.compile(r"\d+")
_SUMMARY_FIRST = re.compile(r"^(?:#|pattern\b|no\b|number\b|id\b)", re.I)
# "#3 Stale data", "Pattern 3", "[[link]] 3": a number that isn't the start of a date (2026-12-01).
_SUMMARY_NUMBER = re.compile(
    r"^(?:\*\*|__)?[ \t]*(?:\[\[[^\]]*\]\][ \t]*)?(?:Pattern[ \t]+)?#?(\d+)\b(?![-/.]\d)", re.I
)


@dataclass
class _Pattern:
    number: int
    heading: str
    lines: list[str]


def _clean(raw: str, limit: int) -> str:
    text = _WIKILINK.sub(r"\1", raw)
    text = _LINK.sub(r"\1", text)
    text = " ".join(_MARKUP.sub("", text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _read(path: Path) -> tuple[str | None, str]:
    """(text, "") or (None, why). A missing file is (None, "missing")."""
    try:
        if path.is_symlink():
            return None, f"unreadable: {path.name} is a symlink"
        if not path.exists():
            return None, "missing"
        if not path.is_file():
            return None, f"unreadable: {path.name} is not a file"
        size = path.stat().st_size
        if size > MAX_AUDIT_BYTES:
            return None, f"too large: {path.name} is {size} bytes"
        return path.read_text(encoding="utf-8"), ""
    except UnicodeDecodeError:
        return None, f"unreadable: {path.name} is not UTF-8"
    except OSError as e:
        return None, f"unreadable: {path.name}: {e.strerror or type(e).__name__}"


def _sections(text: str) -> dict[int, _Pattern]:
    """Each ``Pattern #N`` heading's section; the first one wins when a number repeats."""
    found: dict[int, _Pattern] = {}
    current: _Pattern | None = None
    depth = 0
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        heading = None if in_fence else _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            named = _PATTERN_HEADING.match(heading.group(2))
            if named:
                number = int(named.group(1))
                current = None if number in found else found.setdefault(number, _Pattern(number, heading.group(2), []))
                depth = level
                continue
            if current is not None and level <= depth:
                current = None
        if current is not None:
            current.lines.append(line)
    return found


def _summary_rows(text: str) -> dict[int, dict[str, str]]:
    """The summary table's rows by pattern number: ``{column (lowercased header): cell}``."""
    rows: dict[int, dict[str, str]] = {}
    header: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if header is None:
            lowered = [_clean(c, 60).lower() for c in cells]
            # The audit's own summary table: its first column names the pattern, and one is Status.
            if "status" in lowered and _SUMMARY_FIRST.match(lowered[0]):
                header = lowered
            continue
        if all(set(c) <= set(":- ") for c in cells):
            continue  # the separator row
        named = _SUMMARY_NUMBER.match(cells[0])
        if named:
            rows.setdefault(int(named.group(1)), dict(zip(header, cells, strict=False)))
    return rows


def _title(pattern: _Pattern, row: dict[str, str] | None) -> str:
    named = _PATTERN_HEADING.match(pattern.heading)
    rest = _HEADING_STATUS.sub("", named.group(2) if named else pattern.heading)
    title = _clean(_LEAD_SEP.sub("", rest), TITLE_MAX)
    if not title and row:
        first = next(iter(row.values()), "")
        title = _clean(re.sub(r"^(?:\*\*|__)?[ \t]*(?:Pattern[ \t]+)?#?\d+\b", "", first, flags=re.I), TITLE_MAX)
        title = _clean(_LEAD_SEP.sub("", title), TITLE_MAX)
    return title


def _status(pattern: _Pattern, row: dict[str, str] | None) -> str:
    for line in pattern.lines:
        m = _STATUS_LINE.match(line) or _STATUS_CELL.match(line)
        if m:
            return _clean(m.group(1), 80)
    if row and row.get("status"):
        return _clean(row["status"], 80)
    tag = _HEADING_STATUS.search(pattern.heading)
    return tag.group(1) if tag else ""


def is_open(status: str) -> bool:
    """Does this status text say Open (or reopened)?"""
    return bool(_OPEN.match(re.sub(r"^[^a-z]+", "", status.lower())))


def _dates(text: str, today: _dt.date) -> list[_dt.date]:
    out = []
    for m in _DATE.finditer(text):
        try:
            day = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        if day <= today:
            out.append(day)
    return out


def _first(regex: re.Pattern[str], lines: list[str]) -> str:
    for line in lines:
        m = regex.match(line)
        if m:
            return m.group(m.lastindex or 1)
    return ""


def _row(pattern: _Pattern, row: dict[str, str] | None, status: str, today: _dt.date) -> dict[str, Any]:
    body = "\n".join([pattern.heading, *pattern.lines, *(row.values() if row else [])])
    seen = _dates(body, today)
    regressions = _dates(" ".join(_REGRESSION_DATE.findall(body)), today)
    since = max(regressions) if regressions else (min(seen) if seen else None)
    occurrences_text = _first(_OCCURRENCES_LINE, pattern.lines) or (row or {}).get("occurrences", "")
    occurrences = _INT.search(occurrences_text)
    return {
        "number": pattern.number,
        "title": _title(pattern, row),
        "status": status,
        "regression": bool(regressions) or "regression" in status.lower(),
        "since": since.isoformat() if since else "",
        "days_open": (today - since).days if since else None,
        "last_seen": max(seen).isoformat() if seen else "",
        "occurrences": int(occurrences.group()) if occurrences else None,
        "fix": _clean(_first(_FIX_LINE, pattern.lines), FIX_MAX),
    }


def open_patterns(vault: Path, today: _dt.date, *, limit: int = MAX_PATTERNS) -> dict[str, Any]:
    """The digest: ``{"status", "total", "truncated", "patterns": [...]}``; see the module doc."""
    lay = layout.for_vault(vault)
    text, why = _read(vault / lay["mistake_audit"])
    shard_dir = vault / lay["mistake_audit_dir"]
    shards = sorted(shard_dir.glob("pattern-*.md")) if shard_dir.is_dir() and not shard_dir.is_symlink() else []
    if text is None and not shards:
        return {"status": why, "total": 0, "truncated": False, "patterns": []}
    main = text or ""
    sections = _sections(main)
    rows = _summary_rows(main)
    problems = [why] if text is None and why != "missing" else []
    for path in shards:
        named = _PATTERN_FILE.match(path.stem)
        if not named:
            continue
        body, err = _read(path)
        if body is None:
            problems.append(err)
            continue
        number = int(named.group(1))
        own = _sections(body).get(number)  # the whole file is the pattern: frontmatter and all
        sections[number] = _Pattern(number, own.heading if own else f"Pattern #{number}", body.splitlines())
    for number in rows.keys() - sections.keys():  # a pattern only the summary table names
        sections[number] = _Pattern(number, f"Pattern #{number}", [])
    found = []
    for number in sorted(sections):
        pattern = sections[number]
        row = rows.get(number)
        status = _status(pattern, row)
        if is_open(status):
            found.append(_row(pattern, row, status, today))
    found.sort(key=lambda r: (r["days_open"] is None, -(r["days_open"] or 0), r["number"]))
    return {
        "status": "ok" if not problems else "partial: " + "; ".join(problems[:3]),
        "total": len(found),
        "truncated": len(found) > limit,
        "patterns": found[:limit],
    }


__all__ = ["AUDIT_DIR", "AUDIT_FILE", "MAX_PATTERNS", "is_open", "open_patterns"]
