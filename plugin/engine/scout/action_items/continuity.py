"""The compose-time count-guard and the dropoff audit's id list (*Every open carried item…* in action-items.md).

The brain used to carry this as a multi-line shell script (variables, command substitutions, a
function, process substitution), which a run's permission rules can refuse (#545). It is one call now:
``scoutctl action-items check-continuity``. Same rule: the open ``[#TAG]`` rows in today's file and the
working ``backlog.md`` must be at least those in the latest earlier daily file and the committed backlog,
minus the rows closed today and the rows auto-archived today. A row closed today is a tag open in the earlier
file (or committed backlog) and checked, `- [x] [#TAG]`, in today's file: a ✅ row carried from an earlier day
closes nothing today (#931). A drop the user asks for is a closure too (action-items.md), so there is no other way
for an open tag to leave.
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
OPEN_ROW = re.compile(r"^[ \t]*- \[ \] ")


class ContinuityError(Exception):
    """The check can't run: no daily file for the day."""


@dataclass(frozen=True)
class Continuity:
    previous: str | None  # the earlier daily file's date, or None when there is none
    prev_open: int
    today_open: int
    closed_today: int  # open before, checked today and not open now
    archived_today: int
    missing: tuple[str, ...]  # open before, not open now: what the dropoff audit accounts for

    @property
    def dropped(self) -> bool:
        return self.today_open < self.prev_open - self.closed_today - self.archived_today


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


def open_tags(*texts: str) -> set[str]:
    return {m.group(1) for text in texts for line in text.splitlines() if (m := OPEN_TAG.match(line))}


def closed_tags(text: str) -> set[str]:
    return {m.group(1) for line in text.splitlines() if (m := CLOSED_TAG.match(line))}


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
    return Continuity(
        previous=earlier[0].isoformat() if earlier else None,
        prev_open=len(prev),
        today_open=len(today),
        closed_today=len(closed_tags(today_text) & (prev - today)),
        archived_today=archived_on(folder / "archive", day),
        missing=tuple(sorted(prev - today)),
    )
