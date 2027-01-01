"""*Clean Title, Prose Body, Refs Block*, held to a length: `action-items check-titles`.

The rule (``phases/core/action-items.md``) asks for a task title the owner can
scan: one line of at most :data:`TITLE_MAX` characters, with the detail in the
body after `` — `` and the evidence in the task's context note. Prose alone
didn't hold it. On a mature vault (UI audit, 2026-11) the median title was
about 90 characters and the longest over 260, so the app's lists showed
paragraphs of bold serif. ``Today's Focus`` drifted the same way, to whole
paragraphs per bullet.

What is checked, in today's file:

- every open top-level task whose title is **new or changed**: it must be at
  most :data:`TITLE_MAX` characters. A title is *carried* only when it matches
  the same tag's title in the most recent earlier daily file. Today's own
  commits never make a title carried: a run that committed a long new title
  (it skipped the check, or the check couldn't run) must not have it pass a
  later check that day;
- the :data:`LEGACY_PER_RUN` longest carried titles over the limit in 🔴
  Urgent, so the list people read first converges a few at a time. They are
  picked from the *baseline* (today's file as last committed, else the most
  recent earlier file), never from the file being checked: once a run shortens
  them, re-running the check must not name the next few, or one run would end
  up rewriting every long 🔴 title. Every rewording restarts that item's
  60-day stale clock (*Stale Items Auto-Archive*), which is why the rest wait
  until a run touches the item for a real reason;
- a new or changed title also holds no emoji, no reference (``owner/repo#12``,
  ``#1234``, another task's ``#TAG``, a Linear id) and no `` — `` separator.
  A Linear id counts only when a ``Refs:`` line, an issue link or a wikilink in
  the file uses its team key: ``SOC-2`` and ``COVID-19`` look the same;
- ``## 💡 Today's Focus``: at most :data:`FOCUS_MAX_BULLETS` bullets, each at
  most :data:`FOCUS_MAX_CHARS` characters.

The title is the first ``**bold**`` segment after the ``[#TAG]``; a line with
no bold uses the text before its `` — `` separator.
"""

from __future__ import annotations

import datetime as _dt
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from scout import paths
from scout.action_items.past_due import latest_daily
from scout.action_items.prefetched import daily_lines, unfenced
from scout.action_items.stale import STALE_AFTER_DAYS, last_changed_by_tag, task_blocks

TITLE_MAX = 80
LEGACY_PER_RUN = 5
FOCUS_MAX_BULLETS = 5
FOCUS_MAX_CHARS = 300

_TASK_HEAD_RE = re.compile(r"^- \[[ xX]\]\s+\[#[A-Za-z0-9]{2,8}\]\s*")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_SEPARATOR_RE = re.compile(r"\s[—–]\s")
# Pictographs, dingbats and the clock faces; plain symbols such as → or ™ are text.
_EMOJI_RE = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u231a\u231b\u23e9-\u23fa\u2b05-\u2b55]")
_GITHUB_REF_RE = re.compile(r"[\w.-]+/[\w.-]+#\d+|(?<![\w#&])#\d{2,}\b")  # "#1 priority" is not a reference
_HASHTAG_RE = re.compile(r"(?<![\w#&])#([A-Z0-9]{2,8})\b")
_LINEAR_ID_RE = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]{1,9}-\d+(?![\w-])")
_REFS_RE = re.compile(r"^\s+-\s+Refs:\s*(.*)", re.IGNORECASE)
_WIKILINK_ID_RE = re.compile(r"\[\[(?:[^\]|]*/)?([A-Z][A-Z0-9]{1,9}-\d+)(?:\|[^\]]*)?\]\]")
_ISSUE_URL_RE = re.compile(r"/issue/([A-Z][A-Z0-9]{1,9}-\d+)\b")
_RED = "🔴"
_FOCUS = "💡"


def title_of(line: str) -> str:
    """The title of a task line: its first bold segment, else the text before the separator."""
    head = _TASK_HEAD_RE.match(line)
    rest = line[head.end() :] if head else line
    bold = _BOLD_RE.search(rest)
    if bold:
        return bold.group(1).strip()
    return _SEPARATOR_RE.split(rest, maxsplit=1)[0].strip()


@dataclass(frozen=True)
class TitleFinding:
    label: str  # "[#TAG]" or "Today's Focus"
    problem: str
    tag: str | None = None
    chars: int | None = None
    carried: bool = False


@dataclass(frozen=True)
class TitleCheck:
    checked: int
    findings: list[TitleFinding] = field(default_factory=list)
    # Carried titles over the limit that this run is not asked to shorten.
    long_carried: int = 0

    @property
    def passed(self) -> bool:
        return not self.findings


def _sections(lines: Sequence[str]) -> list[str]:
    """The section emoji (first token of the `## ` heading) each line sits under."""
    out: list[str] = []
    section = ""
    for line in lines:
        if line.startswith("## "):
            heading = line[3:].strip()
            section = heading.split(" ", 1)[0] if heading else ""
        out.append(section)
    return out


def _titles(lines: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Tag → (section, title) for each open top-level task; the first row with a tag wins."""
    sections = _sections(lines)
    out: dict[str, tuple[str, str]] = {}
    for block in task_blocks(list(lines)):
        out.setdefault(block.tag, (sections[block.start], title_of(lines[block.start])))
    return out


def _focus_bullets(lines: Sequence[str]) -> list[str]:
    sections = _sections(lines)
    return [
        line.strip()
        for line, section in zip(lines, sections, strict=True)
        if section == _FOCUS and re.match(r"^[-*]\s+\S", line)
    ]


def _team_keys(lines: Sequence[str]) -> set[str]:
    """The Linear team keys (``PROJ``) the file's references use: Refs lines, wikilinks and issue links."""
    text = "\n".join(lines)
    found = set(_WIKILINK_ID_RE.findall(text)) | set(_ISSUE_URL_RE.findall(text))
    for line in lines:
        if m := _REFS_RE.match(line):
            found.update(_LINEAR_ID_RE.findall(m.group(1)))
    return {ref.rsplit("-", 1)[0] for ref in found}


def _tidy_problems(title: str, teams: set[str], tags: set[str]) -> list[str]:
    """What a new title holds that belongs in the body or on the Refs line."""
    refs = _GITHUB_REF_RE.findall(title)
    refs += [f"#{tag}" for tag in _HASHTAG_RE.findall(title) if tag in tags]
    refs += [i for i in _LINEAR_ID_RE.findall(title) if i.rsplit("-", 1)[0] in teams]
    out = [f"title holds the reference {ref}" for ref in dict.fromkeys(refs)]
    if _EMOJI_RE.search(title):
        out.append("title holds an emoji")
    if _SEPARATOR_RE.search(title):
        out.append("title holds a ` — ` separator")
    return out


def judge(lines: Sequence[str], *, earlier: Sequence[str] = (), committed: Sequence[str] = ()) -> TitleCheck:
    """Check today's ``lines`` against the title and focus limits.

    ``earlier`` is the most recent earlier daily file: a title it already had
    under the same tag is *carried*; anything else is new or changed.
    ``committed`` is today's file as last committed (empty when it has never
    been committed). It only fixes the 🔴 quota, which comes from it when there
    is one, else from ``earlier``, so the quota can't move while a run
    re-checks, and each later run that day gets its next few.
    """
    before = {tag: title for tag, (_section, title) in _titles(earlier).items()}
    base = _titles(committed) if committed else _titles(earlier)
    # The quota: the longest over-limit carried 🔴 titles in the baseline, by their baseline length.
    quota = {
        tag
        for tag, _title in sorted(
            (
                (tag, title)
                for tag, (section, title) in base.items()
                if section == _RED and len(title) > TITLE_MAX and before.get(tag) == title
            ),
            key=lambda t: (-len(t[1]), t[0]),
        )[:LEGACY_PER_RUN]
    }
    findings: list[TitleFinding] = []
    named_red: list[TitleFinding] = []
    long_carried = 0
    current = _titles(lines)
    teams = _team_keys(lines)
    for tag, (_section, title) in current.items():
        n = len(title)
        if before.get(tag) != title:
            findings += [TitleFinding(f"[#{tag}]", p, tag=tag) for p in _tidy_problems(title, teams, set(current))]
        if n <= TITLE_MAX:
            continue
        if before.get(tag) != title:
            findings.append(TitleFinding(f"[#{tag}]", f"title is {n} characters, over {TITLE_MAX}", tag=tag, chars=n))
        elif tag in quota:
            named_red.append(
                TitleFinding(
                    f"[#{tag}]",
                    f"carried 🔴 title is {n} characters, over {TITLE_MAX}",
                    tag=tag,
                    chars=n,
                    carried=True,
                )
            )
        else:
            long_carried += 1
    named_red.sort(key=lambda f: (-(f.chars or 0), f.tag or ""))
    findings += named_red

    bullets = _focus_bullets(lines)
    if len(bullets) > FOCUS_MAX_BULLETS:
        findings.append(TitleFinding("Today's Focus", f"has {len(bullets)} bullets, over {FOCUS_MAX_BULLETS}"))
    for i, bullet in enumerate(bullets, start=1):
        if len(bullet) > FOCUS_MAX_CHARS:
            findings.append(
                TitleFinding(
                    "Today's Focus",
                    f"bullet {i} is {len(bullet)} characters, over {FOCUS_MAX_CHARS}",
                    chars=len(bullet),
                )
            )
    return TitleCheck(checked=len(current), findings=findings, long_carried=long_carried)


def _earlier_lines(data_dir: Path, day: _dt.date) -> list[str]:
    found = latest_daily(data_dir, day - _dt.timedelta(days=1))
    if found is None:
        return []
    try:
        return unfenced(found[1].read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError):
        return []


def _committed_lines(daily: Path) -> list[str]:
    """Today's file as last committed, or nothing (not committed yet, no git, not a repo). Asked from the vault, not
    from ``action-items/``: a repository a run made there would answer instead, and run what its config names."""
    folder = daily.parent
    try:
        out = subprocess.run(
            ["git", "-C", str(folder.parent), "show", "--no-textconv", f"HEAD:./{folder.name}/{daily.name}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return unfenced(out.stdout.splitlines()) if out.returncode == 0 else []


def check_titles(*, data_dir: Path | None = None, today: str) -> TitleCheck:
    """Check today's file. Raises ``PrefetchCheckError`` when it doesn't exist yet."""
    lines = daily_lines(data_dir, today)
    day = _dt.date.fromisoformat(today)
    daily = paths.action_items_daily_path(data_dir, date=day)
    return judge(
        lines,
        earlier=_earlier_lines(paths.data_dir(data_dir), day),
        committed=_committed_lines(daily),
    )


# ----- the whole-file listing (`check-titles --all`) ------------------------------------
#
# The inventory for the one-off title cleanup (#687): every open title over the
# budget, not just the few a run is asked to fix, with each item's stale clock so
# the owner can see what a rewording would cost. It never prints a title, only
# tags and lengths, so its output (and certainly its counts) can be pasted into
# an issue or PR. It reads the vault and writes nothing.

# Length bands for the summary: (label, lowest, highest or None).
BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("81-100", TITLE_MAX + 1, 100),
    ("101-120", 101, 120),
    ("121+", 121, None),
)


@dataclass(frozen=True)
class LongTitle:
    tag: str
    chars: int
    section: str  # the section's emoji, e.g. "🔴"
    carried: bool  # the same title under the same tag in the newest earlier daily file
    last_changed: _dt.date  # when the item's block last changed (*Stale Items Auto-Archive*)
    archive_due: _dt.date  # when the archive takes it if nobody touches it


@dataclass(frozen=True)
class TitleListing:
    date: _dt.date
    checked: int
    long: list[LongTitle] = field(default_factory=list)

    def buckets(self) -> dict[str, int]:
        return {
            label: sum(1 for t in self.long if t.chars >= low and (high is None or t.chars <= high))
            for label, low, high in BUCKETS
        }


def list_long_titles(*, data_dir: Path | None = None, today: str) -> TitleListing:
    """Every open top-level title in ``today``'s file over :data:`TITLE_MAX`, longest first.

    Raises ``PrefetchCheckError`` when the file doesn't exist.
    """
    lines = daily_lines(data_dir, today)
    day = _dt.date.fromisoformat(today)
    root = paths.data_dir(data_dir)
    before = {tag: title for tag, (_section, title) in _titles(_earlier_lines(root, day)).items()}
    # The clock fingerprints the file as the ledger reads it, fenced lines and all; titles come from `lines`.
    raw = paths.action_items_daily_path(root, date=day).read_text(encoding="utf-8").splitlines()
    clock = last_changed_by_tag(raw, data_dir=root, today=day)
    current = _titles(lines)
    long: list[LongTitle] = []
    for tag, (section, title) in current.items():
        if len(title) <= TITLE_MAX:
            continue
        since = clock.get(tag, day)
        long.append(
            LongTitle(
                tag=tag,
                chars=len(title),
                section=section,
                carried=before.get(tag) == title,
                last_changed=since,
                archive_due=since + _dt.timedelta(days=STALE_AFTER_DAYS),
            )
        )
    long.sort(key=lambda t: (-t.chars, t.tag))
    return TitleListing(date=day, checked=len(current), long=long)
