"""Snooze an action item until a future date.

Writes a ``  - snoozed-until: YYYY-MM-DD`` sub-bullet beneath the matched
task line. The task itself stays in place — the sub-bullet is the snooze
marker, and a task has one: snoozing again replaces it, along with any
duplicates that engines before this rule left. v0.5+ list/render layers may
filter out items whose snooze marker is in the future.

Returns an `Event` describing the mutation. v0.4 mutators emit Events
but nothing persists them yet; v0.5 will add the SQLite event store.
See v0.4 spec §13.2.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from scout import config, paths
from scout.action_items._common import TASK_LINE_RE, own_sub_lines, resolve_target, sub_bullet_indent
from scout.action_items.edit_lock import exclusive_edit
from scout.action_items.parser import parse_file
from scout.action_items.writer import insert_below, replace_lines_with_one
from scout.errors import ActionItemError
from scout.events import Event, now_iso
from scout.ids import new_ulid

_MARKER_RE = re.compile(r"^\s+[-*+]\s+snoozed-until\s*:", re.IGNORECASE)
_FROM_KIND_RE = re.compile(r"\(from-kind:\s*([A-Za-z]+)\)")
# The kind the app sends for a section with no priority of its own, such as its Snoozed list.
_NO_PRIORITY = "neutral"


def _today(data_dir: Path | None = None) -> dt.date:
    """Today in the configured day-boundary zone (scout.config.today, #207).

    Indirection so tests can monkeypatch the date without freezing time.
    """
    return config.today(data_dir)


@exclusive_edit
def snooze(
    *,
    until: dt.date,
    by_id: str | None = None,
    by_subject: str | None = None,
    from_kind: str | None = None,
    date: dt.date | None = None,
    data_dir: Path | None = None,
) -> Event:
    """Snooze today's (or `date`'s) action item until `until`.

    Past dates for `until` are accepted intentionally — the v0.5 event-store
    filtering layer is the canonical place for "is this still relevant?" logic.
    Callers may want to pre-validate `until > today` themselves.

    Exactly one of `by_id` or `by_subject` must be provided. `by_id` is
    a stable `[#TAG]` id (2-8 [A-Z0-9], >=1 letter); `by_subject` is a case-insensitive
    substring match against open-status raw lines (legacy fallback for
    lines that haven't been prefixed yet).
    """
    if not isinstance(until, dt.date):
        raise ActionItemError(f"snooze: until must be a date, got {type(until).__name__}")
    target_path = paths.action_items_daily_path(data=data_dir, date=date or _today(data_dir))

    # Parse if file exists; otherwise pass empty items list and let
    # resolve_target produce the right error (unknown prefix for by_id,
    # no-match for by_subject). This preserves the by_id-unknown-prefix
    # contract: that error fires before any file existence check.
    items = parse_file(target_path) if target_path.exists() else []
    match, item_ulid, via = resolve_target(
        items=items,
        data_dir=data_dir if data_dir is not None else paths.data_dir(),
        by_id=by_id,
        by_subject=by_subject,
    )

    # The optional `(from-kind: <kind>)` tail lets downstream renderers
    # (and the next day's consolidation pass) recover the source section's
    # priority kind when the task carries forward. Without it, an urgent
    # task that lands under `## 🛌 Snoozed` on the target day loses its
    # visual urgency.
    # A task snoozed again without one, or from the app's Snoozed list, keeps
    # the kind it already carries.
    lines = target_path.read_text(encoding="utf-8").splitlines()
    old = {n: line for n, line in own_sub_lines(lines, task_line_number=match.line_number) if _MARKER_RE.match(line)}
    if not from_kind or from_kind == _NO_PRIORITY:
        kinds = [m.group(1) for line in old.values() if (m := _FROM_KIND_RE.search(line))]
        from_kind = kinds[0] if kinds else from_kind
    marker = f"{sub_bullet_indent(match.raw_line)}- snoozed-until: {until.isoformat()}"
    if from_kind:
        marker += f" (from-kind: {from_kind})"
    if old:
        # Below a child task the app would read the marker as the child's.
        after_child = any(TASK_LINE_RE.match(line) for line in lines[match.line_number : min(old) - 1])
        below = match.line_number if after_child else None
        replace_lines_with_one(target_path, line_numbers=old, text=marker, below=below)
    else:
        insert_below(target_path, line_number=match.line_number, text=marker)

    payload: dict[str, object] = {
        "item_id": item_ulid,
        "via": via,
        "title": match.title,
        "until": until.isoformat(),
    }
    if from_kind:
        payload["from_kind"] = from_kind
    return Event(
        id=new_ulid(),
        ts=now_iso(),
        kind="action_item.snoozed",
        source="cli:snooze",
        payload=payload,
    )
