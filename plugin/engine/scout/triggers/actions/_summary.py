"""One-line event summaries shared by the action handlers."""

from __future__ import annotations

from scout.plain_text import one_line
from scout.triggers.config import Trigger
from scout.triggers.sources.base import ConnectorEvent

_SUMMARY_FIELD_ORDER = ("text", "title", "slot_key", "reason")
MAX_SUMMARY_CHARS = 280


def summarize(trigger: Trigger, event: ConnectorEvent) -> str:
    """``[trigger:<id>] <source>/<type>: <best content field>`` on one line.

    The content is someone else's text (a Slack message, a pull request's title): folded to one line, so it can't
    start a heading, a list item or another trigger's block in ``needs-attention.md`` or a message."""
    fields = event.normalized_match_fields
    content = next(
        (str(fields[k]) for k in _SUMMARY_FIELD_ORDER if fields.get(k)),
        event.source_event_id,
    )
    content = one_line(content, limit=MAX_SUMMARY_CHARS)
    return f"[trigger:{trigger.id}] {one_line(event.source)}/{one_line(event.match_type)}: {content}"
