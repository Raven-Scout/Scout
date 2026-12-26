"""``scoutctl action-items find``: look a task up without reading a whole file.

The backlog holds every open task that isn't today's, so in a busy vault it is
the longest file a run could read, and what a run reads early it carries through
every later turn. A run only needs the few backlog tasks its news is about.
``find`` prints those, verbatim, from today's file and the backlog, with the
lines they stand on, so the run can Read just those lines before editing one.

A term matches a task when every word of it is in the task's block (its line and
the indented lines under it), in any order. Case, accents and the kind of quote or
dash don't count, and a word also matches the start of a longer one ("invoice" finds
"invoices"). A number never matches part of a longer number. ``owner/repo#N`` also
finds the pull request's or issue's GitHub link, and a task that writes it as plain
``repo#N``. A tag (``[#AB12]``, ``#AB12``) finds that task, and tasks that mention it.

Read-only. It never says less than it knows: a term with no match is named, and
matches that didn't fit in the output are named with their terms, or counted once
there are too many to name.
"""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import paths
from scout.action_items import stale
from scout.ids import leading_prefix_pattern

# Claude Code cuts a command's output at 30,000 characters; stay well inside it, so
# what is left out is named here and never silently cut.
MAX_CHARS = 20_000
# How many matches that didn't fit are named; past this they are counted, or the names alone pass that limit.
MAX_NAMED = 60
_OPEN_ROW = re.compile(r"^- \[ \]\s+")
_GITHUB_URL = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/(?:pull|issues)/(\d+)", re.IGNORECASE)
_WORD = re.compile(r"\S+")
_REF = re.compile(r"[\w.-]+/([\w.-]+#\d+)")
# Notes and connectors write quotes and dashes either way; NFKD leaves these as they are.
_PLAIN = str.maketrans(dict.fromkeys("‘’ʼ", "'") | dict.fromkeys("“”", '"') | dict.fromkeys("‐‑‒–—−", "-"))
# Only spans are read from the row this makes (see _blocks); it never reaches the output.
_STAND_IN_TAG = "[#X0]"


@dataclass(frozen=True)
class Found:
    """An open task that matched: where it is, what matched and its lines, verbatim."""

    file: str  # vault-relative
    start: int  # 1-based, first line
    end: int  # 1-based, last line
    section: str
    tag: str | None
    terms: tuple[str, ...]
    lines: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "start_line": self.start,
            "end_line": self.end,
            "section": self.section,
            "tag": self.tag,
            "terms": list(self.terms),
            "text": "\n".join(self.lines),
        }


@dataclass(frozen=True)
class FindResult:
    found: list[Found]
    unmatched: list[str]  # terms no open task matches
    searched: list[tuple[str, int]]  # (file, open tasks searched)

    def to_json(self) -> dict[str, Any]:
        return {
            "found": [f.to_json() for f in self.found],
            "unmatched": self.unmatched,
            "searched": [{"file": name, "open_tasks": n} for name, n in self.searched],
        }


def fold(text: str) -> str:
    """``text`` without case or accents and with plain quotes and dashes, for comparing."""
    decomposed = unicodedata.normalize("NFKD", text).translate(_PLAIN)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _word_pattern(word: str) -> re.Pattern[str]:
    # Not after a letter or digit. After "_" is fine: that is how a task's italics start.
    start = r"(?<![^\W_])" if re.match(r"\w", word) else ""
    end = r"(?!\d)" if word[-1:].isdigit() else ""
    either = [start + re.escape(word)]
    if ref := _REF.fullmatch(word):
        either.append(r"(?<![\w./-])" + re.escape(ref.group(1)))  # never another owner's repo#N
    return re.compile(f"(?:{'|'.join(either)}){end}")


def _term_patterns(term: str) -> list[re.Pattern[str]]:
    words = [w for w in (raw.strip("[](),;:\"'`") for raw in _WORD.findall(fold(term))) if w]
    return [_word_pattern(w) for w in words]


def _haystack(block: Sequence[str]) -> str:
    text = "\n".join(block)
    refs = [f"{owner}/{repo}#{n}" for owner, repo, n in _GITHUB_URL.findall(text)]
    return fold("\n".join([text, *refs]))


def _blocks(lines: list[str]) -> list[stale.TaskBlock]:
    """Every top-level open task, an untagged one included.

    ``stale.task_blocks`` decides what is a live task (not fenced, not commented out) and what
    belongs to it, but skips a row with no tag; a stand-in tag lets it see those too."""
    seen = []
    for line in lines:
        opener = _OPEN_ROW.match(line)
        if opener and not leading_prefix_pattern().match(line[opener.end() :]):
            line = f"{line[: opener.end()]}{_STAND_IN_TAG} {line[opener.end() :]}"
        seen.append(line)
    return stale.task_blocks(seen)


def _tag(line: str) -> str | None:
    opener = _OPEN_ROW.match(line)
    match = leading_prefix_pattern().match(line[opener.end() :]) if opener else None
    return match.group(0).strip()[2:-1] if match else None


def _search(name: str, text: str, terms: Sequence[tuple[str, list[re.Pattern[str]]]]) -> tuple[list[Found], int]:
    lines = text.splitlines()
    found = []
    blocks = _blocks(lines)
    for block in blocks:
        body = lines[block.start : block.end]
        haystack = _haystack(body)
        hits = tuple(term for term, words in terms if all(w.search(haystack) for w in words))
        if not hits:
            continue
        section = next((h[3:].strip() for h in reversed(lines[: block.start]) if h.startswith("## ")), "")
        found.append(Found(name, block.start + 1, block.end, section, _tag(body[0]), hits, tuple(body)))
    return found, len(blocks)


def find(terms: Sequence[str], *, data_dir: Path | None = None, date: _dt.date) -> FindResult:
    """Every open task in ``date``'s daily file and the backlog that any of ``terms`` matches.

    The daily file comes first, then the backlog, each in file order. A missing file holds no
    tasks; one that can't be read raises, since "no match" would be a guess."""
    vault = paths.data_dir(data_dir)
    asked: list[tuple[str, list[re.Pattern[str]]]] = []
    for term in dict.fromkeys(t.strip() for t in terms):
        words = _term_patterns(term)
        if not words:
            raise ValueError(f"nothing to look for in {term!r}")
        asked.append((term, words))
    if not asked:
        raise ValueError("give at least one thing to look for")

    result = FindResult([], [], [])
    daily = paths.action_items_daily_path(vault, date=date)
    sources: list[tuple[Path, str | None]] = [
        (daily, daily.read_text(encoding="utf-8") if daily.is_file() else None),
        (stale.backlog_path(vault), stale.read_backlog(vault)),
    ]
    for path, text in sources:
        if text is None:
            continue
        name = f"action-items/{path.name}"
        rows, open_tasks = _search(name, text, asked)
        result.found.extend(rows)
        result.searched.append((name, open_tasks))
    matched = {term for f in result.found for term in f.terms}
    result.unmatched.extend(term for term, _ in asked if term not in matched)
    return result


def _clip(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def format_result(result: FindResult, *, max_chars: int = MAX_CHARS) -> str:
    """The plain-text answer: matches, then what matched nothing, then what didn't fit."""
    out: list[str] = []
    left_out: list[Found] = []
    size = 0
    for f in result.found:
        lines = f"{f.start}" if f.start == f.end else f"{f.start}-{f.end}"
        entry = "\n".join([f"{f.file}:{lines} · {f.section} · matches {', '.join(f.terms)}", *f.lines, ""])
        # Once one doesn't fit, none after it is printed: what is shown is a clean prefix.
        if left_out or (out and size + len(entry) > max_chars):
            left_out.append(f)
            continue
        out.append(entry)
        size += len(entry) + 1
    for term in result.unmatched:
        out.append(f"No open task matches: {term}")
    if left_out:
        out.append(f"{len(left_out)} more matched and did not fit. Ask again with more words, or by tag:")
        for f in left_out[:MAX_NAMED]:
            tag = f"[#{f.tag}]" if f.tag else "(no tag)"
            out.append(f"  {f.file}:{f.start} {tag} · matches {_clip(', '.join(f.terms))}")
        if len(left_out) > MAX_NAMED:
            out.append(f"  and {len(left_out) - MAX_NAMED} more, not named here")
    where = ", ".join(f"{name} ({n} open)" for name, n in result.searched) or "no daily file and no backlog"
    out.append(f"Searched {where}.")
    return "\n".join(out) + "\n"
