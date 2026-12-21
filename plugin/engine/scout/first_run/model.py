"""The shared data model every ``scoutctl try`` source produces and the ranker consumes.

An :class:`Item` is already redacted and clipped when it is built: the source readers are the only
code that ever sees raw text.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

# The file an earlier `scoutctl try` leaves in a folder it wrote: that folder is Scout's own, never a source.
TRY_MARKER = ".scout-try.json"

Kind = Literal["session_open", "session_ask", "branch", "todo", "checkbox", "note_line"]


@dataclass(frozen=True)
class Item:
    project: str
    kind: Kind
    text: str
    ref: str
    at: datetime  # timezone-aware, UTC
    path: str
    repeats: int = 1
    id: str = ""  # assigned by mine()


@dataclass
class SourceReport:
    name: str
    items: list[Item]
    counts: dict[str, int]
    skipped: str | None = None
    unreadable: list[str] = field(default_factory=list)  # folders that are there but can't be listed, as shown


def cannot_list(folder: Path) -> bool:
    """True for a folder that is there but can't be listed (permissions, macOS privacy settings); False if missing."""
    try:
        os.scandir(folder).close()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    return False


@dataclass(frozen=True)
class MineContext:
    home: Path
    claude_home: Path
    vault: Path
    now: datetime
    days: int
    deadline: float  # a time.monotonic() value; sources stop reading files once it has passed
