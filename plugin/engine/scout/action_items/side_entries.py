"""Inbox and Loose ends bullets: the key `dismiss` records for each.

Mirrors the app's `SideEntry`: the key is the entry's link, else its bare URL,
else its text after any `Source — ` prefix. `drop_dismissed` removes listed
entries deterministically, so a dismissal holds even if a run re-adds one.
"""

from __future__ import annotations

import re

SIDE_SECTION_TITLES = frozenset({"inbox", "loose ends"})

_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"https?://\S+")
_BULLET_RE = re.compile(r"^\s*-\s+(?P<rest>.+?)\s*$")
_TASK_RE = re.compile(r"^\s*-\s+\[[ xX]\]")
_H2_RE = re.compile(r"^##\s+(?P<title>.+?)\s*$")
_TRAILING_NOTE_RE = re.compile(r"\s*\(.*?\)\s*$")


def side_entry_key(bullet: str) -> str:
    parts = bullet.split(" — ")
    rest = (" — ".join(parts[1:]) if len(parts) > 1 else bullet).strip()
    if m := _LINK_RE.search(rest):
        return m.group(2)
    if m := _BARE_URL_RE.search(rest):
        return m.group(0)
    return rest


def is_side_section(heading: str) -> bool:
    """An Inbox or Loose ends `##` heading, with or without a leading emoji
    or a trailing note such as `(3)`. The app's `SideEntry` agrees."""
    m = _H2_RE.match(heading)
    if m is None:
        return False
    title = _TRAILING_NOTE_RE.sub("", m.group("title")).lower()
    words = title.split(maxsplit=1)
    after_emoji = words[1] if len(words) == 2 and not words[0][0].isalnum() else None
    return title in SIDE_SECTION_TITLES or after_emoji in SIDE_SECTION_TITLES


def dismissed_entries(lines: list[str], dismissed: set[str]) -> list[range]:
    """Each Inbox or Loose ends bullet whose key is dismissed, as the range of lines it owns
    (the bullet, then the lines indented under it)."""
    found: list[range] = []
    in_side = False
    head: int | None = None
    dropped_indent = 0
    for i, line in enumerate(lines):
        indent = len(line) - len(line.lstrip())
        if head is not None and line.strip() and indent > dropped_indent:
            found[-1] = range(head, i + 1)
            continue
        head = None
        if line.startswith("## "):
            in_side = is_side_section(line)
        elif line.startswith("# "):
            in_side = False
        elif in_side and not _TASK_RE.match(line) and (m := _BULLET_RE.match(line)):
            if side_entry_key(m.group("rest")) in dismissed:
                head, dropped_indent = i, indent
                found.append(range(i, i + 1))
    return found


def drop_dismissed(lines: list[str], dismissed: set[str]) -> list[str]:
    """`lines` without the Inbox and Loose ends bullets whose key is dismissed,
    and without the lines indented under them."""
    gone = {i for span in dismissed_entries(lines, dismissed) for i in span}
    return [line for i, line in enumerate(lines) if i not in gone] if gone else lines
