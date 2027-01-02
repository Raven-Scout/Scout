"""Where a briefing or consolidation should look, told at the end of its prompt (`scoutctl pre-session where-to-look`).

SKILL.md says "since the last run" in many places and leaves the session to work out when that was; a wrong guess
silently misses days. This gives the time, and the Slack channel the owner writes to Scout in. It says where to READ
only: where a wrap goes is SKILL.md's to say (tests/unit/test_runner_wrap_channel_neutral.py).
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from scout.action_items.precommit import enabled_connectors
from scout.config import resolve_timezone
from scout.linear_activity import last_good_run, since_last_run
from scout.typed_config import load

# Both end up in the run's prompt: anything but a Slack member id, or a short plain name, is left out.
_MEMBER_ID = re.compile(r"[UW][A-Z0-9]{5,20}")
_NAME = re.compile(r"[^\W\d_][\w.'’-]{0,29}(?: [\w.'’-]{1,30}){0,3}")


def where_to_look(vault: Path, now: datetime, mode: str | None = None) -> str:
    """The lines for this run; ``mode`` is its slot, as a weekend briefing counts what other runs don't."""
    zone = resolve_timezone(vault)

    def when(at: datetime) -> str:
        local = at.astimezone(zone)
        return f"{local:%A %Y-%m-%d %H:%M} ({local.tzname()})"

    since, last = since_last_run(vault, now, mode), last_good_run(vault, now, mode)
    line = (
        f'- For this run, "the last run" is the last one that read your sources, so "since the last run" means since '
        f"{when(since)}: in every source your run mode covers, read everything new from then on."
    )
    if last is None:
        line += " No such run is on record, so nothing older has been read: say so in the run notes."
    elif last < since:
        line += f" That run was on {when(last)}, too long ago to read it all: say in the wrap which days weren't read."
    lines = [line]
    cfg = load(vault)
    member = cfg.get_str("user.slack_user_id")
    if _MEMBER_ID.fullmatch(member) and "slack" in enabled_connectors(vault):
        name = cfg.get_str("user.name").strip()
        name = name if _NAME.fullmatch(name) else "the owner"
        lines.append(
            f"- In the Slack direct message channel `{member}`, {name} sometimes writes to you: read what {name} wrote "
            "there in that time, replies in threads too. This is a place to read; SKILL.md says where to send."
        )
    return "\n".join(lines)
