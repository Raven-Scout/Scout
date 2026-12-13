"""The compose-time count-guard and the dropoff audit's id list (*Every open carried item…* in action-items.md).

The brain used to carry this as a multi-line shell script (variables, command substitutions, a
function, process substitution), which a run's permission rules can refuse (#545). It is one call now:
``scoutctl action-items check-continuity``. Same rule: the open ``[#TAG]`` rows in today's file and the
working ``backlog.md`` must be at least those in the latest earlier daily file and the committed backlog,
minus the rows closed today, the rows auto-archived today, and the rows the user dropped on an explicit
directive (#931). A drop counts only with both: the run's record, ``- Dropped [#TAG] — <the directive>`` in today's
🪵 Run notes, and the proof, which a run can't write: a ``//==<<`` (or ``scout: user:``) line in that task's block of
an action-items file, added by one of the owner's own (interactive-lane) commits since the day before the earlier
file. Lanes come from :func:`scout.changes.scan.lane_of` and the run-commit ledger, as for inline comments.
"""

from __future__ import annotations

import datetime as _dt
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from scout import paths

OPEN_TAG = re.compile(r"^[ \t]*- \[ \] \[#([A-Z0-9]{2,8})\]")
CLOSED = re.compile(r"^\s*- \[x\] ")
OPEN_ROW = re.compile(r"^[ \t]*- \[ \] ")
DROP_FORMAT = "- Dropped [#TAG] — <the directive>"
_DROP = re.compile(r"^[-*]\s+Dropped\s+\[#([A-Z0-9]{2,8})\]\s+[—–-]\s*\S")
_TOP_TASK = re.compile(r"^- \[[ xX]\] \[#([A-Z0-9]{2,8})\]")
_RS, _US = "\x1e", "\x1f"
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")


class ContinuityError(Exception):
    """The check can't run: no daily file for the day."""


@dataclass(frozen=True)
class Continuity:
    previous: str | None  # the earlier daily file's date, or None when there is none
    prev_open: int
    today_open: int
    closed_today: int
    archived_today: int
    dropped_today: int  # open before, gone now, recorded as dropped, and the owner's directive on it is in git
    missing: tuple[str, ...]  # open before, not open now: what the dropoff audit accounts for
    unproven_drops: tuple[str, ...] = ()  # recorded as dropped, but no directive of the owner's on it in git

    @property
    def dropped(self) -> bool:
        return self.today_open < self.prev_open - self.closed_today - self.archived_today - self.dropped_today


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _committed(folder: Path, name: str) -> str:
    """``name`` as last committed, or "" (not committed, no git, not a repo)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(folder), "show", f"HEAD:./{name}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout if out.returncode == 0 else ""


def open_tags(*texts: str) -> set[str]:
    return {m.group(1) for text in texts for line in text.splitlines() if (m := OPEN_TAG.match(line))}


def directive_drops(text: str) -> set[str]:
    """Tags with a ``- Dropped [#TAG] — <the directive>`` line in ``text``'s 🪵 Run notes."""
    from scout.action_items.prefetched import run_note_entries

    return {
        m.group(1)
        for entry in run_note_entries(text.splitlines())
        for line in entry
        if (m := _DROP.match(line.strip()))
    }


def owner_directed(vault: Path, folder: Path, since: _dt.date) -> set[str]:
    """Tags whose block in a daily action-items file or ``backlog.md`` got a ``//==<<`` / ``scout: user:`` line from
    one of the owner's interactive commits since ``since``. Empty when git can't be read: no proof, no drop."""
    from scout.changes.inline import MARKERS
    from scout.changes.scan import _git, _git_timed, _Runs, lane_of

    rel = folder.relative_to(vault).as_posix() if folder.is_relative_to(vault) else "action-items"
    specs = (f"{rel}/action-items-*.md", f"{rel}/backlog.md")
    listing, _ = _git_timed(
        vault, "log", "--no-merges", f"--since={since.isoformat()}T00:00:00", "-G//==<<|scout: user:",
        f"--format={_RS}%H{_US}%s", "--", *specs,
    )  # fmt: skip
    ledger: _Runs | None = None
    tags: set[str] = set()
    for rec in (listing or "").split(_RS):
        sha, _, subject = rec.strip("\n").partition(_US)
        if not sha or lane_of(subject) != "interactive":
            continue
        ledger = ledger or _Runs(vault)
        if lane_of(subject, ledger.get(sha)) != "interactive":
            continue
        patch, _ = _git_timed(
            vault, "show", "--format=", "-U0", "--no-ext-diff", "--no-textconv", "--text", sha, "--", *specs
        )
        added: dict[str, set[int]] = {}  # file -> the new file's line numbers this commit added a marker on
        path, at = "", 0
        for line in (patch or "").splitlines():
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else ""
            elif hunk := _HUNK.match(line):
                at = int(hunk.group(1))
            elif path and line.startswith("+"):
                if any(m in line for m in MARKERS):
                    added.setdefault(path, set()).add(at)
                at += 1
        for path, numbers in added.items():
            tag = None
            for number, line in enumerate((_git(vault, "show", f"{sha}:{path}") or "").splitlines(), start=1):
                if top := _TOP_TASK.match(line):
                    tag = top.group(1)
                elif line.strip() and not line[0].isspace():
                    tag = None
                if tag and number in numbers:
                    tags.add(tag)
    return tags


def archived_on(archive: Path, day: _dt.date) -> int:
    """Open rows (nested ones too) under ``day``'s heading in the stale-items archive files."""
    mark = f"## {day.isoformat()} "
    n = 0
    for path in sorted(archive.glob("stale-items-*.md")):
        on = False
        for line in _read(path).splitlines():
            if line.startswith(mark):
                on = True
            elif line.startswith("## "):
                on = False
            elif on and OPEN_ROW.match(line):
                n += 1
    return n


def check_continuity(data_dir: Path | None, day: _dt.date) -> Continuity:
    from scout.action_items.past_due import latest_daily

    vault = paths.data_dir(data_dir)
    folder = paths.action_items_dir(vault)
    daily = paths.action_items_daily_path(vault, date=day)
    if not daily.is_file():
        raise ContinuityError(f"no daily file for {day.isoformat()} ({daily})")
    today_text = _read(daily)
    today = open_tags(today_text, _read(folder / "backlog.md"))
    earlier = latest_daily(vault, day - _dt.timedelta(days=1))
    prev = open_tags(_read(earlier[1]), _committed(folder, "backlog.md")) if earlier else set()
    noted = directive_drops(today_text) & (prev - today)
    proven = noted & owner_directed(vault, folder, earlier[0] - _dt.timedelta(days=1)) if earlier and noted else set()
    return Continuity(
        previous=earlier[0].isoformat() if earlier else None,
        prev_open=len(prev),
        today_open=len(today),
        closed_today=sum(1 for line in today_text.splitlines() if CLOSED.match(line)),
        archived_today=archived_on(folder / "archive", day),
        dropped_today=len(proven),
        missing=tuple(sorted(prev - today)),
        unproven_drops=tuple(sorted(noted - proven)),
    )
