"""No open task may vanish between daily files (*Continuity-Dropoff Audit* in action-items.md).

The brain used to carry this as a multi-line shell script (variables, command substitutions, a
function, process substitution), which a run's permission rules can refuse (#545). It is one call now:
``scoutctl action-items check-continuity``. Same rule: the open ``[#TAG]`` rows in today's file and the
working ``backlog.md`` must be at least those in the latest earlier daily file and the committed backlog,
minus the rows closed today and the rows auto-archived today. A row closed today is a tag open in the earlier
file (or committed backlog) and checked, `- [x] [#TAG]`, in today's file: a ✅ row carried from an earlier day
closes nothing today (#931). A drop the user asks for is a closure too (action-items.md), so there is no other way
for an open tag to leave.

It compares ids, not totals: a count holds when one task vanishes on a day another is added, or when a carried
task is given a new tag, and both lose a task. Rows in a fence or an HTML comment aren't live on either side.
"""

from __future__ import annotations

import datetime as _dt
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from scout import paths

OPEN_TAG = re.compile(r"^[ \t]*- \[ \] \[#([A-Z0-9]{2,8})\]")
CLOSED_TAG = re.compile(r"^[ \t]*- \[[xX]\] \[#([A-Z0-9]{2,8})\]")


class ContinuityError(Exception):
    """The check can't run: no daily file for the day."""


@dataclass(frozen=True)
class Continuity:
    previous: str | None  # the earlier daily file's date, or None when there is none
    prev_open: int
    today_open: int
    closed_today: int  # open before, checked today and not open now
    archived_today: int  # open before, auto-archived today and not open now
    missing: tuple[str, ...]  # open before, and none of open, closed or archived now

    @property
    def dropped(self) -> bool:
        return bool(self.missing)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _committed(folder: Path, name: str) -> str:
    """``name`` as last committed, or "" (not committed, no git, not a repo). Asked from the vault, not from
    ``folder``: a repository a run made there would answer instead, and run what its config names."""
    try:
        out = subprocess.run(
            ["git", "-C", str(folder.parent), "show", "--no-textconv", f"HEAD:./{folder.name}/{name}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout if out.returncode == 0 else ""


def live_lines(text: str) -> list[str]:
    """``text``'s lines, the ones in a fence or a multi-line HTML comment (a deleted row's audit trail) blanked."""
    out: list[str] = []
    fenced = commented = False
    for line in text.splitlines():
        if commented:
            commented = "-->" not in line
            out.append("")
        elif line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            out.append("")
        elif fenced:
            out.append("")
        else:
            commented = "<!--" in line and "-->" not in line.rsplit("<!--", 1)[1]
            out.append(line)
    return out


def open_tags(*texts: str) -> set[str]:
    return {m.group(1) for text in texts for line in live_lines(text) if (m := OPEN_TAG.match(line))}


def closed_tags(*texts: str) -> set[str]:
    return {m.group(1) for text in texts for line in live_lines(text) if (m := CLOSED_TAG.match(line))}


def archived_on(archive: Path, day: _dt.date) -> set[str]:
    """The open tags (nested ones too) under ``day``'s heading in the stale-items archive files."""
    mark = f"## {day.isoformat()} "
    tags: set[str] = set()
    for path in sorted(archive.glob("stale-items-*.md")):
        on = False
        for line in _read(path).splitlines():
            if line.startswith("## "):
                on = line.startswith(mark)
            elif on and (m := OPEN_TAG.match(line)):
                tags.add(m.group(1))
    return tags


def open_before(vault: Path, day: _dt.date) -> tuple[str | None, set[str]]:
    """The latest earlier daily file's date, and the tags open in it or in the committed backlog.
    ``(None, set())`` when there is no earlier file."""
    from scout.action_items.past_due import latest_daily

    earlier = latest_daily(vault, day - _dt.timedelta(days=1))
    if earlier is None:
        return None, set()
    return earlier[0].isoformat(), open_tags(_read(earlier[1]), _committed(paths.action_items_dir(vault), "backlog.md"))


def check_continuity(data_dir: Path | None, day: _dt.date) -> Continuity:
    vault = paths.data_dir(data_dir)
    folder = paths.action_items_dir(vault)
    daily = paths.action_items_daily_path(vault, date=day)
    if not daily.is_file():
        raise ContinuityError(f"no daily file for {day.isoformat()} ({daily})")
    today_text, backlog = _read(daily), _read(folder / "backlog.md")
    today = open_tags(today_text, backlog)
    previous, prev = open_before(vault, day)
    gone = prev - today
    closed = gone & closed_tags(today_text, backlog)
    archived = (gone - closed) & archived_on(folder / "archive", day)
    return Continuity(
        previous=previous,
        prev_open=len(prev),
        today_open=len(today),
        closed_today=len(closed),
        archived_today=len(archived),
        missing=tuple(sorted(gone - closed - archived)),
    )
