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
from scout.linear_activity import since_last_run
from scout.typed_config import load

# The id ends up in the run's prompt, so anything but a Slack member id is left out.
_MEMBER_ID = re.compile(r"[UW][A-Z0-9]{5,20}")


def where_to_look(vault: Path, now: datetime) -> str:
    since = since_last_run(vault, now).astimezone(resolve_timezone(vault))
    lines = [
        f'- For this run, "since the last run" means since {since:%A %Y-%m-%d %H:%M} ({since.tzname()}): in every '
        "source your run mode covers, read everything new from then on."
    ]
    cfg = load(vault)
    member = cfg.get_str("user.slack_user_id")
    if _MEMBER_ID.fullmatch(member) and "slack" in enabled_connectors(vault):
        name = " ".join(cfg.get_str("user.name").split()) or "The owner"
        lines.append(
            f"- {name} sometimes writes to you in the Slack direct message channel `{member}`: read what {name} wrote "
            "there in that time, replies in threads too. This is a place to read; SKILL.md says where to send."
        )
    return "\n".join(lines)
