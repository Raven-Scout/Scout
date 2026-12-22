"""scoutctl action-items sub-app.

Top-level imports are intentionally minimal — Typer + stdlib + scout.errors.
Each subcommand imports its scout.action_items.* module inside the function
body so scoutctl startup latency is unaffected (Plan 1 perf rule, enforced
by tests/perf/test_no_heavy_imports.py).
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json as _json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer

from scout.errors import ActionItemError
from scout.plural import count, have

if TYPE_CHECKING:
    from scout.events import Event

app = typer.Typer(help="Action-items operations.", no_args_is_help=True)


@app.command("mark-done")
def cli_mark_done(
    subject: str | None = typer.Option(None, "--subject", help="Substring of task title (legacy fallback)."),
    by_id: str | None = typer.Option(None, "--by-id", help="Stable [#TAG] id (2-8 [A-Z0-9], >=1 letter)."),
    undo: bool = typer.Option(False, "--undo", help="Reopen a completed task (flip [x]/[X] back to [ ])."),
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). When given, its grandparent is the data dir.",
    ),
) -> None:
    """Mark a task done (or reopen it with --undo)."""
    from scout.action_items.mark_done import mark_done

    if (subject is None) == (by_id is None):
        raise ActionItemError("mark-done requires exactly one of --subject or --by-id")

    # Backward compat: if a path argument is given, its grandparent serves as
    # the data dir (path lives at <data_dir>/action-items/<file>.md). The
    # filename's date is used to pin which daily file to operate on.
    data_dir: Path | None = None
    date: _dt.date | None = None
    if path is not None:
        data_dir = path.parent.parent
        # Filename: action-items-YYYY-MM-DD.md
        stem = path.stem  # e.g. action-items-2026-04-15
        try:
            date = _dt.date.fromisoformat(stem.removeprefix("action-items-"))
        except ValueError as e:
            raise ActionItemError(f"unrecognized daily filename: {path.name}") from e

    mark_done(by_id=by_id, by_subject=subject, date=date, data_dir=data_dir, undo=undo)


@app.command("snooze")
def cli_snooze(
    until: str = typer.Option(..., "--until", help="YYYY-MM-DD"),
    subject: str | None = typer.Option(None, "--subject", help="Substring of task title (legacy fallback)."),
    by_id: str | None = typer.Option(None, "--by-id", help="Stable [#TAG] id (2-8 [A-Z0-9], >=1 letter)."),
    from_kind: str | None = typer.Option(
        None,
        "--from-kind",
        help=(
            "Source section kind (e.g. 'urgent', 'todo'). Recorded in the snoozed-until marker so a "
            "carry-forward can recover the original priority on the target day."
        ),
    ),
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). When given, its grandparent is the data dir.",
    ),
) -> None:
    """Snooze a task until a date."""
    from scout.action_items.snooze import snooze

    if (subject is None) == (by_id is None):
        raise ActionItemError("snooze requires exactly one of --subject or --by-id")

    try:
        target_date = _dt.date.fromisoformat(until)
    except ValueError as e:
        raise ActionItemError(f"--until: invalid date {until!r}") from e

    # Backward compat: if a path argument is given, its grandparent serves as
    # the data dir (path lives at <data_dir>/action-items/<file>.md). The
    # filename's date is used to pin which daily file to operate on.
    data_dir: Path | None = None
    date: _dt.date | None = None
    if path is not None:
        data_dir = path.parent.parent
        stem = path.stem  # e.g. action-items-2026-04-15
        try:
            date = _dt.date.fromisoformat(stem.removeprefix("action-items-"))
        except ValueError as e:
            raise ActionItemError(f"unrecognized daily filename: {path.name}") from e

    snooze(
        by_id=by_id,
        by_subject=subject,
        from_kind=from_kind,
        until=target_date,
        date=date,
        data_dir=data_dir,
    )


@app.command("add-comment")
def cli_add_comment(
    comment: str = typer.Option(..., "--comment", help="Comment text to append beneath the task."),
    subject: str | None = typer.Option(None, "--subject", help="Substring of task title (legacy fallback)."),
    by_id: str | None = typer.Option(None, "--by-id", help="Stable [#TAG] id (2-8 [A-Z0-9], >=1 letter)."),
    author: str = typer.Option(
        "scout", "--author", help="Comment attribution (default: scout). GUI passes the signed-in user."
    ),
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). When given, its grandparent is the data dir.",
    ),
) -> None:
    """Add a comment beneath a task."""
    from scout.action_items.add_comment import add_comment

    if (subject is None) == (by_id is None):
        raise ActionItemError("add-comment requires exactly one of --subject or --by-id")

    # Backward compat: if a path argument is given, its grandparent serves as
    # the data dir (path lives at <data_dir>/action-items/<file>.md). The
    # filename's date is used to pin which daily file to operate on.
    data_dir: Path | None = None
    date: _dt.date | None = None
    if path is not None:
        data_dir = path.parent.parent
        stem = path.stem  # e.g. action-items-2026-04-15
        try:
            date = _dt.date.fromisoformat(stem.removeprefix("action-items-"))
        except ValueError as e:
            raise ActionItemError(f"unrecognized daily filename: {path.name}") from e

    add_comment(by_id=by_id, by_subject=subject, comment=comment, author=author, date=date, data_dir=data_dir)


@app.command("delete-comment")
def cli_delete_comment(
    subject: str | None = typer.Option(None, "--subject", help="Substring of task title (legacy fallback)."),
    by_id: str | None = typer.Option(None, "--by-id", help="Stable [#TAG] id (2-8 [A-Z0-9], >=1 letter)."),
    index: int | None = typer.Option(None, "--index", help="1-based index of the comment to delete."),
    text: str | None = typer.Option(None, "--text", help="Case-insensitive substring of the comment body."),
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). When given, its grandparent is the data dir.",
    ),
) -> None:
    """Delete a comment from a task."""
    from scout.action_items.delete_comment import delete_comment

    if (subject is None) == (by_id is None):
        raise ActionItemError("delete-comment requires exactly one of --subject or --by-id")
    if (index is None) == (text is None):
        raise ActionItemError("delete-comment requires exactly one of --index or --text")

    data_dir: Path | None = None
    date: _dt.date | None = None
    if path is not None:
        data_dir = path.parent.parent
        stem = path.stem
        try:
            date = _dt.date.fromisoformat(stem.removeprefix("action-items-"))
        except ValueError as e:
            raise ActionItemError(f"unrecognized daily filename: {path.name}") from e

    delete_comment(
        by_id=by_id,
        by_subject=subject,
        index=index,
        text=text,
        date=date,
        data_dir=data_dir,
    )


@app.command("edit-comment")
def cli_edit_comment(
    new_text: str = typer.Option(..., "--new-text", help="Replacement body for the comment."),
    subject: str | None = typer.Option(None, "--subject", help="Substring of task title (legacy fallback)."),
    by_id: str | None = typer.Option(None, "--by-id", help="Stable [#TAG] id (2-8 [A-Z0-9], >=1 letter)."),
    index: int | None = typer.Option(None, "--index", help="1-based index of the comment to edit."),
    text: str | None = typer.Option(None, "--text", help="Case-insensitive substring of the comment body."),
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). When given, its grandparent is the data dir.",
    ),
) -> None:
    """Replace the text of a comment on a task."""
    from scout.action_items.edit_comment import edit_comment

    if (subject is None) == (by_id is None):
        raise ActionItemError("edit-comment requires exactly one of --subject or --by-id")
    if (index is None) == (text is None):
        raise ActionItemError("edit-comment requires exactly one of --index or --text")

    data_dir: Path | None = None
    date: _dt.date | None = None
    if path is not None:
        data_dir = path.parent.parent
        stem = path.stem
        try:
            date = _dt.date.fromisoformat(stem.removeprefix("action-items-"))
        except ValueError as e:
            raise ActionItemError(f"unrecognized daily filename: {path.name}") from e

    edit_comment(
        new_text=new_text,
        by_id=by_id,
        by_subject=subject,
        index=index,
        text=text,
        date=date,
        data_dir=data_dir,
    )


@app.command("render")
def cli_render(
    path: Path | None = typer.Argument(None),
) -> None:
    """Render a daily action-items file as the HTML dashboard."""
    from scout import paths
    from scout.action_items.render import render

    target = path or paths.action_items_daily_path()
    sys.stdout.write(render(target))


def _daily_target(path: Path | None) -> tuple[Path | None, _dt.date | None]:
    """A daily-file path argument pins the data dir (its grandparent) and the date (its stem)."""
    if path is None:
        return None, None
    try:
        return path.parent.parent, _dt.date.fromisoformat(path.stem.removeprefix("action-items-"))
    except ValueError as e:
        raise ActionItemError(f"unrecognized daily filename: {path.name}") from e


def _require_one_selector(command: str, subject: str | None, by_id: str | None) -> None:
    if (subject is None) == (by_id is None):
        raise ActionItemError(f"{command} requires exactly one of --subject or --by-id")


def _duration_minutes(text: str, flag: str) -> int:
    from scout.planning.durations import parse_duration

    try:
        return parse_duration(text)
    except ValueError as e:
        raise ActionItemError(f"{flag}: invalid duration {text!r} (use e.g. 15m, 45m, 1h, 1h15m)") from e


_SUBJECT_HELP = "Substring of task title (legacy fallback)."
_BY_ID_HELP = "Stable [#TAG] id (2-8 [A-Z0-9], >=1 letter)."
_PATH_HELP = "Daily markdown file (default: today). When given, its grandparent is the data dir."


@app.command("set-estimate")
def cli_set_estimate(
    duration: str = typer.Argument(..., help="Planned time on the grid, e.g. 45m or 1h15m."),
    raw: str | None = typer.Option(None, "--raw", help="The estimate before the buffer or calibration factor."),
    kind: str | None = typer.Option(None, "--kind", help="Kind of work, e.g. deep, shallow, comms, review."),
    subject: str | None = typer.Option(None, "--subject", help=_SUBJECT_HELP),
    by_id: str | None = typer.Option(None, "--by-id", help=_BY_ID_HELP),
    path: Path | None = typer.Argument(None, help=_PATH_HELP),
) -> None:
    """Write or replace the `- estimate:` marker under a task (/scout-plan)."""
    from scout.action_items.plan_marks import set_estimate

    _require_one_selector("set-estimate", subject, by_id)
    minutes = _duration_minutes(duration, "duration")
    raw_minutes = _duration_minutes(raw, "--raw") if raw is not None else None
    data_dir, date = _daily_target(path)
    set_estimate(
        minutes=minutes,
        raw_minutes=raw_minutes,
        kind=kind,
        by_id=by_id,
        by_subject=subject,
        date=date,
        data_dir=data_dir,
    )


@app.command("set-block")
def cli_set_block(
    day: str = typer.Option(..., "--date", help="YYYY-MM-DD of the calendar block."),
    start: str = typer.Option(..., "--start", help="HH:MM, on the planning grid."),
    end: str = typer.Option(..., "--end", help="HH:MM, on the planning grid."),
    event_id: str | None = typer.Option(None, "--event-id", help="Calendar event id of the block."),
    subject: str | None = typer.Option(None, "--subject", help=_SUBJECT_HELP),
    by_id: str | None = typer.Option(None, "--by-id", help=_BY_ID_HELP),
    path: Path | None = typer.Argument(None, help=_PATH_HELP),
) -> None:
    """Write or replace the `- block:` marker under a task (/scout-plan)."""
    from scout.action_items.plan_marks import set_block

    _require_one_selector("set-block", subject, by_id)
    data_dir, date = _daily_target(path)
    set_block(
        day=day,
        start=start,
        end=end,
        event_id=event_id,
        by_id=by_id,
        by_subject=subject,
        date=date,
        data_dir=data_dir,
    )


@app.command("clear-block")
def cli_clear_block(
    subject: str | None = typer.Option(None, "--subject", help=_SUBJECT_HELP),
    by_id: str | None = typer.Option(None, "--by-id", help=_BY_ID_HELP),
    path: Path | None = typer.Argument(None, help=_PATH_HELP),
) -> None:
    """Remove the `- block:` marker from a task, if it has one."""
    from scout.action_items.plan_marks import clear_block

    _require_one_selector("clear-block", subject, by_id)
    data_dir, date = _daily_target(path)
    clear_block(by_id=by_id, by_subject=subject, date=date, data_dir=data_dir)


@app.command("clear-plan")
def cli_clear_plan(
    subject: str | None = typer.Option(None, "--subject", help=_SUBJECT_HELP),
    by_id: str | None = typer.Option(None, "--by-id", help=_BY_ID_HELP),
    path: Path | None = typer.Argument(None, help=_PATH_HELP),
) -> None:
    """Remove every plan marker (estimate, block, actual) from a task."""
    from scout.action_items.plan_marks import clear_plan

    _require_one_selector("clear-plan", subject, by_id)
    data_dir, date = _daily_target(path)
    clear_plan(by_id=by_id, by_subject=subject, date=date, data_dir=data_dir)


@app.command("set-actual")
def cli_set_actual(
    duration: str = typer.Argument(..., help="Time the task really took, on the grid, e.g. 1h."),
    on: str | None = typer.Option(None, "--on", help="YYYY-MM-DD the work happened (default: today)."),
    subject: str | None = typer.Option(None, "--subject", help=_SUBJECT_HELP),
    by_id: str | None = typer.Option(None, "--by-id", help=_BY_ID_HELP),
    path: Path | None = typer.Argument(None, help=_PATH_HELP),
) -> None:
    """Record the `- actual:` time and add the sample to the estimate calibration log."""
    from scout.action_items.plan_marks import set_actual

    _require_one_selector("set-actual", subject, by_id)
    minutes = _duration_minutes(duration, "duration")
    data_dir, date = _daily_target(path)
    set_actual(minutes=minutes, on=on, by_id=by_id, by_subject=subject, date=date, data_dir=data_dir)


@app.command("list")
def cli_list(
    path: Path | None = typer.Argument(None, help=_PATH_HELP),
    include_done: bool = typer.Option(False, "--include-done", help="Also list items already marked done."),
    priority: str | None = typer.Option(
        None, "--priority", help="Only items of this priority: high, medium, low, or its emoji (🔴 🟡 🟢)."
    ),
    section: str | None = typer.Option(None, "--section", help="Only items in this section."),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
    with_plan: bool = typer.Option(False, "--with-plan", help="With --json: add each item's estimate/block/actual."),
) -> None:
    """List the tasks in a daily file, as text or JSON."""
    from scout import paths
    from scout.action_items.list import PRIORITY_ALIASES, format_items, list_items

    if with_plan and not json_out:
        raise typer.BadParameter("--with-plan needs --json", param_hint="--with-plan")
    if priority is not None and priority not in PRIORITY_ALIASES:
        raise typer.BadParameter(
            f"unknown priority {priority!r}; expected one of {', '.join(PRIORITY_ALIASES)}",
            param_hint="--priority",
        )
    if path is not None and not path.exists():
        raise ActionItemError(f"list: file not found: {path}")
    target = path or paths.action_items_daily_path()
    items = list_items(target, include_done=include_done, priority=priority, section=section)
    if json_out:
        payload: list[dict[str, Any]] = [
            {
                "title": i.title,
                "priority": i.priority,
                "status": i.status,
                "section": i.section,
                "short_prefix": i.short_prefix,
            }
            for i in items
        ]
        if with_plan:
            from scout.action_items.plan_marks import read_plan_marks

            for row, item in zip(payload, items, strict=True):
                row["plan"] = read_plan_marks(target, task_line_number=item.line_number).to_json_dict()
        sys.stdout.write(_json.dumps(payload) + "\n")
    else:
        sys.stdout.write(format_items(items))


@app.command("new-prefix")
def cli_new_prefix(
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). Used to derive data_dir for the id-map.",
    ),
) -> None:
    """Print a fresh `[#XXXX]` Crockford prefix not currently in the id-map.

    Briefing/consolidation/dreaming prompts call this once per new task line
    so every task carries a stable identifier from creation. Output is bare
    (no `[#]` brackets, no newline-prefix) so callers can interpolate it
    directly into a task line:

        prefix=$(scoutctl action-items new-prefix)
        echo "- [ ] [#${prefix}] **subject** body" >> "$DAILY"

    Reads existing id-map.json and the topic tags in topics.md to avoid
    collision; does NOT register the new prefix — registration happens when
    the action-items writer next sees the line with the prefix attached.
    """
    from scout import paths
    from scout.action_items.topics import topic_tags
    from scout.id_map import IdMap
    from scout.ids import new_short_prefix

    data_dir = path.parent.parent if path is not None else paths.data_dir()
    id_map = IdMap.load(data_dir)
    prefix = new_short_prefix(exclude=id_map.in_use_prefixes() | topic_tags(data_dir))
    sys.stdout.write(prefix + "\n")


@app.command("materialize")
def cli_materialize(
    date: str | None = typer.Option(
        None, "--date", help="Target day YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
) -> None:
    """Ensure today's daily file exists and is COMPLETE (daily-file completeness invariant).

    If the daily file is missing, copy the most recent prior daily file
    (up to 7 days back) verbatim under a fresh date header and a provisional
    banner, so no session or app surface ever renders a missing/stub list.
    Deterministic and idempotent — a no-op when the file already exists.
    Runner preambles call this before every session (Pattern #110 backstop).

    First, on every call, daily files dated more than 7 days before the day
    move into `action-items/archive/` (the action-items phase's Step 0). A
    name the archive already holds stays where it is: nothing is overwritten.
    """
    from scout.action_items.materialize import archive_old_daily_files, materialize, target_day

    target_date: _dt.date | None = None
    if date is not None:
        try:
            target_date = _dt.date.fromisoformat(date)
        except ValueError as e:
            raise ActionItemError(f"--date: invalid date {date!r}") from e

    # The archive counts back from the real today (or the eval's pinned day), never from a later
    # --date: a future --date must not sweep this week's files into archive/.
    today = target_day(data_dir)[0]
    archived = archive_old_daily_files(data_dir, min(target_date, today) if target_date else today)
    for name in archived.moved:
        sys.stdout.write(f"materialize: archived action-items/{name} -> action-items/archive/{name}\n")
    for name in archived.kept:
        sys.stderr.write(
            f"materialize: left action-items/{name} in place: archive/ already has one, or it would not move\n"
        )
    if archived.error:
        sys.stderr.write(f"materialize: archiving old daily files failed: {archived.error}\n")
    created = materialize(data_dir=data_dir, date=target_date)
    if created is None:
        sys.stdout.write("materialize: nothing to do (daily file exists or no prior file within 7 days)\n")
    else:
        sys.stdout.write(f"materialize: created {created}\n")


@app.command("archive-stale")
def cli_archive_stale(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to clean, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    days: int | None = typer.Option(
        None, "--days", min=1, help="Archive items whose text is unchanged for this many days (default: 60)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would move; write nothing."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
) -> None:
    """Move open items nobody has touched for 60+ days into the monthly stale-items archive.

    `materialize` already does this once a day when it creates the day's
    file; run this to apply it to a file that already exists. Items move
    verbatim to `action-items/archive/stale-items-YYYY-MM.md` — nothing is
    deleted.
    """
    from contextlib import nullcontext

    from scout import paths
    from scout.action_items.fit import apply_lock
    from scout.action_items.stale import STALE_AFTER_DAYS, archive_stale
    from scout.config import today

    vault = data_dir or paths.data_dir()
    if date is None:
        day = today(vault)
    else:
        try:
            day = _dt.date.fromisoformat(date)
        except ValueError as e:
            raise ActionItemError(f"--date: invalid date {date!r}") from e
    # It rewrites the daily file and the backlog: like fit, never race a live run (the run's own call goes ahead).
    with nullcontext() if dry_run else apply_lock(vault):
        archived = archive_stale(data_dir=vault, date=day, max_age_days=days or STALE_AFTER_DAYS, dry_run=dry_run)
    if not archived:
        sys.stdout.write("archive-stale: nothing untouched long enough to archive\n")
        return
    verb = "would archive" if dry_run else "archived"
    noun = "item" if len(archived) == 1 else "items"
    sys.stdout.write(f"archive-stale: {verb} {len(archived)} {noun}:\n")
    for item in archived:
        sys.stdout.write(f"  [#{item.tag}] unchanged since {item.last_changed.isoformat()}\n")


@app.command("fit")
def cli_fit(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to fit, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    apply: bool | None = typer.Option(
        None,
        "--apply/--dry-run",
        help="Write the changes, or only report them (default: action_items.fit in scout-config.yaml).",
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
) -> None:
    """Keep today's daily file to its budget: backlog, open-task cap, context notes, Recently Completed.

    Moves 🅿️ Parked, 🟢 Watching and 🟡 tasks not due within 14 days to
    `action-items/backlog.md` (and backlog 🟡 tasks that came due back), spills
    the bottom of 🟡 past the open-task cap, moves extra prose sub-bullets to
    each task's context note and deletes completed Recently Completed entries
    past 3 days (git keeps them). No open task is deleted. `materialize` runs it once a day; with
    `action_items.fit: report` (the default) it only reports, to
    `.scout-logs/action-items-fit.json`.
    """
    from scout import paths
    from scout.action_items.budget import load_settings
    from scout.action_items.fit import apply_lock, fit
    from scout.config import today

    vault = data_dir or paths.data_dir()
    if date is None:
        day = today(vault)
    else:
        try:
            day = _dt.date.fromisoformat(date)
        except ValueError as e:
            raise ActionItemError(f"--date: invalid date {date!r}") from e
    settings = load_settings(vault)
    writing = settings.fit == "apply" if apply is None else apply
    if writing:
        # Like retitle: never race a live run's edits (a fit the run starts itself goes ahead).
        with apply_lock(vault):
            result = fit(data_dir=vault, date=day, apply=True, settings=settings)
    else:
        result = fit(data_dir=vault, date=day, apply=False, settings=settings)
    if result is None:
        raise ActionItemError(f"no daily file for {day.isoformat()}")
    applied = result.applied
    if json_out:
        sys.stdout.write(_json.dumps({"applied": applied, "mode": settings.fit, **result.to_json()}) + "\n")
        return
    if not result.changed:
        sys.stdout.write("fit: nothing to move — the daily file already fits\n")
    else:
        verb = "fitted" if applied else "would fit (dry run; `--apply` or action_items.fit: apply writes)"
        sys.stdout.write(f"fit: {verb}: {result.summary()}\n")
        for move in result.moves:
            sys.stdout.write(f"  [#{move.tag}] {move.section} → {move.to} ({move.reason})\n")
    if result.conflicts:
        sys.stdout.write(
            "fit: open in both files with different text, left alone (merge by hand): "
            + ", ".join(f"[#{t}]" for t in result.conflicts)
            + "\n"
        )
    if applied:
        sys.stdout.write("fit: re-read the daily file and backlog.md before editing either\n")


@app.command("check-size")
def cli_check_size(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
) -> None:
    """Check today's daily file against its budget (`action_items.budget` in scout-config.yaml).

    Measures the file's size, its open tasks and the tasks carrying more prose
    sub-bullets than allowed. Exit codes: 0 = within the target, 1 = over the
    target or the hard limit (a warning: follow what it prints, then note it in
    this run's 🪵 Run notes), 2 = cannot check.
    """
    from scout import paths
    from scout.action_items.budget import load_settings, measure

    name = "check-size"
    day = _check_day(name, date, data_dir)
    vault = data_dir or paths.data_dir()
    target = paths.action_items_daily_path(vault, date=_dt.date.fromisoformat(day))
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise _cannot_check(name, e, json_out) from e
    from scout.action_items.fit import report_conflicts

    settings = load_settings(vault)
    budget = settings.budget
    report = measure(text, budget)
    conflicts = report_conflicts(vault, day=_dt.date.fromisoformat(day))
    level = report.level(budget)
    if json_out:
        payload = {"day": day, **report.to_json(budget), "conflicts": conflicts}
        sys.stdout.write(_json.dumps(payload) + "\n")
    elif level == "ok":
        sys.stdout.write(f"{name}: within budget ({report.bytes / 1024:.1f} KB, {report.open_tasks} open tasks)\n")
    else:
        label = "over the hard limit" if level == "hard" else "over the target"
        sys.stdout.write(f"{name}: {label}:\n")
        for problem in report.problems(budget):
            sys.stdout.write(f"  {problem}\n")
        first = (
            "Run `scoutctl action-items fit`, re-read the daily file and backlog.md, then shorten"
            if settings.fit == "apply"
            else "`fit` is in report mode, so don't run it; shorten"
        )
        sys.stdout.write(
            f"{first} anything this run wrote past the item format, and add `action items over budget: "
            "<these numbers>` to this run's 🪵 Run notes entry.\n"
        )
    if conflicts and not json_out:
        sys.stdout.write(
            f"{name}: open twice with different text (fit left both copies): "
            + ", ".join(f"[#{t}]" for t in conflicts)
            + ". Merge each into one row if this run has the news; otherwise note it in 🪵 Run notes.\n"
        )
    if level != "ok":
        raise typer.Exit(code=1)


@app.command("check-review-requests")
def cli_check_review_requests(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="Pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """List pre-fetched review requests today's action items don't account for.

    A request is accounted for by a task naming its `owner/repo#N` or PR URL, a
    `- Skipped review request <ref> — <reason>` line, or a dismissed URL. Run it
    before committing a briefing or consolidation. Exit codes: 0 = all
    accounted for, 1 = some listed (resolve each), 2 = cannot check.
    """
    from scout.action_items.review_requests import SKIP_LINE_FORMAT, ReviewCheckError, check_review_requests
    from scout.config import today

    if date is not None:
        try:
            _dt.date.fromisoformat(date)
        except ValueError:
            sys.stdout.write(f"check-review-requests: --date: invalid date {date!r}\n")
            raise typer.Exit(code=2) from None
    day = date or today(data_dir).isoformat()
    try:
        result = check_review_requests(data_dir=data_dir, today=day, context=context)
    except ReviewCheckError as e:
        if json_out:
            sys.stdout.write(_json.dumps({"error": str(e)}) + "\n")
        else:
            sys.stdout.write(f"check-review-requests: cannot check — {e}\n")
        raise typer.Exit(code=2) from e

    if json_out:
        rows = [{"ref": r.ref, "url": r.url, "title": r.title} for r in result.unaccounted]
        sys.stdout.write(_json.dumps({"checked": len(result.checked), "unaccounted": rows}) + "\n")
    elif not result.checked:
        sys.stdout.write("check-review-requests: no review requests were pre-fetched\n")
    elif not result.unaccounted:
        n = len(result.checked)
        noun = "request is" if n == 1 else "requests are"
        sys.stdout.write(f"check-review-requests: all {n} pre-fetched review {noun} accounted for\n")
    else:
        sys.stdout.write(
            f"check-review-requests: {len(result.unaccounted)} of {len(result.checked)} pre-fetched review "
            "requests are not in today's action items:\n"
        )
        for r in result.unaccounted:
            sys.stdout.write(f"  {r.ref} — {r.title} — {r.url}\n")
        sys.stdout.write(
            f"Classify each with `gh pr view` and place it, or add a run-notes line: `{SKIP_LINE_FORMAT}`.\n"
        )
    if result.unaccounted:
        raise typer.Exit(code=1)


@app.command("check-continuity")
def cli_check_continuity(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """The compose-time count-guard: no open item may vanish between daily files.

    Counts the unique open `[#TAG]` rows in today's file plus the working
    backlog.md against the latest earlier daily file plus the committed
    backlog, less the rows closed today (open before, checked today) and
    those auto-archived today, and
    lists the ids open before but not now, for the dropoff audit. Run it
    before committing. Exit codes: 0 = the count holds, 1 = it dropped
    (expand the collapsed items), 2 = cannot check.
    """
    from scout.action_items.continuity import ContinuityError, check_continuity

    name = "check-continuity"
    day = _check_day(name, date, data_dir)
    try:
        result = check_continuity(data_dir, _dt.date.fromisoformat(day))
    except ContinuityError as e:
        raise _cannot_check(name, e, json_out) from e
    if json_out:
        sys.stdout.write(
            _json.dumps({**dataclasses.asdict(result), "missing": list(result.missing), "dropped": result.dropped})
            + "\n"
        )
    elif result.previous is None:
        sys.stdout.write(f"{name}: no earlier daily file to compare with\n")
    else:
        verdict = "dropped" if result.dropped else "holds"
        sys.stdout.write(
            f"{name}: open rows {result.prev_open} ({result.previous}) → {result.today_open} today, "
            f"{result.closed_today} closed, {result.archived_today} auto-archived: the count {verdict}\n"
        )
        if result.dropped:
            sys.stdout.write("Items were collapsed: expand them back into individual rows before committing.\n")
        if result.missing:
            sys.stdout.write("Open before, not open now (account for each): " + " ".join(result.missing) + "\n")
    if result.dropped:
        raise typer.Exit(code=1)


def _check_day(name: str, date: str | None, data_dir: Path | None) -> str:
    from scout.config import today

    if date is not None:
        try:
            _dt.date.fromisoformat(date)
        except ValueError:
            sys.stdout.write(f"{name}: --date: invalid date {date!r}\n")
            raise typer.Exit(code=2) from None
    return date or today(data_dir).isoformat()


def _cannot_check(name: str, error: Exception, json_out: bool) -> typer.Exit:
    if json_out:
        sys.stdout.write(_json.dumps({"error": str(error)}) + "\n")
    else:
        sys.stdout.write(f"{name}: cannot check — {error}\n")
    return typer.Exit(code=2)


@app.command("check-linear-delta")
def cli_check_linear_delta(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="Pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """Check today's 📋 Scout Digest reports your own Linear activity since the last run.

    With a Linear API key (`~/.scout-secrets/linear-api-key`) the runner
    pre-fetches that activity, and every pre-fetched issue must be named under
    `### Your Linear Activity` on a line this run wrote. Without one, this run
    must add a bullet under that heading, built from the Linear connector. A
    line already in the file before the session doesn't count. Run it before committing
    a briefing or consolidation. Exit codes: 0 = reported, 1 = not yet, 2 =
    cannot check.
    """
    from scout.action_items.linear_delta import HEADING, check_linear_delta
    from scout.action_items.prefetched import PrefetchCheckError

    name = "check-linear-delta"
    day = _check_day(name, date, data_dir)
    try:
        result = check_linear_delta(data_dir=data_dir, today=day, context=context)
    except PrefetchCheckError as e:
        raise _cannot_check(name, e, json_out) from e

    since = result.since or "the last run"
    if json_out:
        rows = [{"identifier": i.identifier, "title": i.title, "actions": list(i.actions)} for i in result.unreported]
        sys.stdout.write(
            _json.dumps(
                {
                    "status": result.status,
                    "since": result.since,
                    "prefetched": None if result.prefetched is None else len(result.prefetched),
                    "reported": result.reported,
                    "unreported": rows,
                    "truncated": result.truncated,
                    "passed": result.passed,
                }
            )
            + "\n"
        )
    elif result.prefetched == ():
        sys.stdout.write(f"{name}: no own Linear activity since {since} was pre-fetched\n")
    elif result.prefetched is not None and result.passed:
        n = len(result.prefetched)
        noun = "issue is" if n == 1 else "issues are"
        sys.stdout.write(f"{name}: all {n} pre-fetched Linear {noun} under ### {HEADING}\n")
    elif result.prefetched is not None:
        sys.stdout.write(
            f"{name}: {len(result.unreported)} of {len(result.prefetched)} issues you acted on in Linear since "
            f"{since} are not under ### {HEADING} in today's 📋 Scout Digest:\n"
        )
        for i in result.unreported:
            state = f" (now {i.state})" if i.state else ""
            sys.stdout.write(f"  {i.identifier} — {i.title} — {', '.join(i.actions)}{state}\n")
        sys.stdout.write(
            "Add a bullet for each: the identifier, what you did, and where it stands now. A line that was "
            "already there before this run doesn't count: update it with this run's action.\n"
        )
    elif result.passed:
        sys.stdout.write(f"{name}: reported under ### {HEADING} (not pre-fetched: {result.status or 'unknown'})\n")
    else:
        sys.stdout.write(
            f"{name}: your Linear activity was not pre-fetched ({result.status or 'unknown'}). Query the Linear "
            f"connector for the issues you created, moved, commented on or edited since {since}, and list each "
            f"under ### {HEADING} in today's 📋 Scout Digest. If there were none, write `- None since {since}`; "
            "if Linear could not be read, write `- Linear unavailable: <error>`. Bullets already there before "
            "this run don't count.\n"
        )
    if result.truncated and not json_out:
        sys.stdout.write(
            "  note: the pre-fetch hit a limit (linear_own_activity_truncated); check the Linear connector for "
            f"anything else you did since {since}.\n"
        )
    if not result.passed:
        raise typer.Exit(code=1)


@app.command("check-red-polls")
def cli_check_red_polls(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="Pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """List the 🔴 project Slack channels today's file doesn't say were polled.

    The runner pre-fetches every 🔴 project's `slack_channels:`; each must
    appear on a `🔴 channels polled: …` line (by `#name` or id) on this run's
    🪵 Run notes entry: one that wasn't in the file before the session, so an
    earlier run's line doesn't count. Run it before committing a briefing or
    consolidation. Exit codes: 0 = all listed, 1 = some missing, 2 = cannot check.
    """
    from scout.action_items.prefetched import PrefetchCheckError
    from scout.action_items.red_polls import POLLED_LINE_FORMAT, check_red_polls

    name = "check-red-polls"
    day = _check_day(name, date, data_dir)
    try:
        result = check_red_polls(data_dir=data_dir, today=day, context=context)
    except PrefetchCheckError as e:
        raise _cannot_check(name, e, json_out) from e

    if json_out:
        rows = [{"project": c.project, "id": c.id, "name": c.name} for c in result.unpolled]
        sys.stdout.write(
            _json.dumps(
                {
                    "checked": len(result.channels),
                    "unpolled": rows,
                    "unconfigured": list(result.unconfigured),
                    "has_entry": result.has_entry,
                }
            )
            + "\n"
        )
    else:
        if not result.channels:
            sys.stdout.write(f"{name}: no 🔴 project declares a Slack channel\n")
        elif not result.unpolled:
            n = len(result.channels)
            sys.stdout.write(f"{name}: all {n} 🔴 project channel{'s' if n != 1 else ''} listed as polled\n")
        else:
            where = (
                "on this run's 🪵 Run notes entry"
                if result.has_entry
                else "(today's 🪵 Run notes has no entry from this run yet)"
            )
            sys.stdout.write(
                f"{name}: {len(result.unpolled)} of {len(result.channels)} 🔴 project channels are not listed "
                f"as polled {where}:\n"
            )
            for c in result.unpolled:
                sys.stdout.write(f"  {c.label} — {c.project}\n")
            sys.stdout.write(
                "Read each with `slack_read_channel` since the last run, then list it on this run's 🪵 Run notes "
                f"entry: `{POLLED_LINE_FORMAT}` (add `(unavailable: <error>)` after one you could not read).\n"
            )
        for project in result.unconfigured:
            sys.stdout.write(f"  note: 🔴 project {project} has no slack_channels: frontmatter; add it\n")
    if result.unpolled:
        raise typer.Exit(code=1)


@app.command("check-demotion")
def cli_check_demotion(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="Pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """Check today's file follows *Past-Due Tasks Step Down* for each pre-fetched past-due task.

    The runner pre-fetches every past-due 🔴/🟡 task with its quiet days and
    branch (`past_due_tasks`). A `step_down` task must be out of 🔴, read
    `due <date>; still want this?` and have a dated `stepped down, past due
    with no news` line in its context note; a `park` task must be in 🅿️ Parked
    with its text unchanged; a `hold` task must not be parked, asked "still
    want this?" or given that line. New evidence this run recorded (a dated
    note line, a comment, a new due date) restarts the count. Run it before
    committing a briefing or consolidation. Exit codes: 0 = all on their
    branch, 1 = some are not, 2 = cannot check.
    """
    from scout.action_items.past_due import check_demotion
    from scout.action_items.prefetched import PrefetchCheckError

    name = "check-demotion"
    day = _check_day(name, date, data_dir)
    try:
        result = check_demotion(data_dir=data_dir, today=day, context=context)
    except PrefetchCheckError as e:
        raise _cannot_check(name, e, json_out) from e

    if json_out:
        sys.stdout.write(
            _json.dumps(
                {
                    "checked": [t.to_json() for t in result.checked],
                    "released": list(result.released),
                    "findings": [{"tag": f.tag, "branch": f.branch, "problem": f.problem} for f in result.findings],
                    "passed": result.passed,
                }
            )
            + "\n"
        )
    elif not result.checked and not result.findings:
        sys.stdout.write(f"{name}: no past-due 🔴/🟡 tasks\n")
    elif result.passed:
        counts = ", ".join(
            f"{n} {b}" for b in ("hold", "step_down", "park") if (n := sum(t.branch == b for t in result.checked))
        )
        sys.stdout.write(f"{name}: every past-due task is on its branch ({counts})\n")
    else:
        tags = sorted({f.tag for f in result.findings})
        sys.stdout.write(f"{name}: {len(tags)} past-due task{'s' if len(tags) != 1 else ''} off their branch:\n")
        for f in result.findings:
            sys.stdout.write(f"  [#{f.tag}] ({f.branch}) {f.problem}\n")
        sys.stdout.write(
            "step_down: 🟡 at most, body `— due <date>; still want this?`, and a dated "
            "`- YYYY-MM-DD: stepped down, past due with no news` line in action-items/context/<TAG>.md. "
            "park: move it to 🅿️ Parked as it stood. hold: place it under the usual rules. Fix each, then run "
            "this again.\n"
        )
    if not result.passed:
        raise typer.Exit(code=1)


@app.command("check-tier-ceiling")
def cli_check_tier_ceiling(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="The pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """Check each dated task in today's file against *Deadline-Distance Ceiling*.

    The due date is the `due <date>` in the task's body (or, if today's body
    has none, in the newest earlier daily file, then the due date of a Linear
    issue the task names). 30+ days out: 🟢 at most; 7–29: 🟡 at most; under 7:
    🔴 allowed; under 3 and your move: 🔴, so a 🟡 task that doesn't say
    `waiting on` or `nudge` is named. Each open Linear issue assigned to you
    with a due date (pre-fetched as `linear_assigned_due`) must have a task
    line in a tier section. Past-due tasks are `check-demotion`'s; tasks with
    no due date aren't checked. A `- Ceiling override [#TAG] — <reason>` line
    (or `[PROJ-123]` for an issue) in 🪵 Run notes accepts it as it stands.
    Run it before committing a briefing or consolidation.
    Exit codes: 0 = all within their ceiling, 1 = some are not, 2 = cannot check.
    """
    from scout.action_items.prefetched import PrefetchCheckError
    from scout.action_items.tier_ceiling import OVERRIDE_FORMAT, check_tier_ceiling

    name = "check-tier-ceiling"
    day = _check_day(name, date, data_dir)
    try:
        result = check_tier_ceiling(data_dir=data_dir, today=day, context=context)
    except PrefetchCheckError as e:
        raise _cannot_check(name, e, json_out) from e

    if json_out:
        sys.stdout.write(
            _json.dumps(
                {
                    "checked": [p.to_json() for p in result.checked],
                    "assigned": None
                    if result.assigned is None
                    else [{"identifier": i.identifier, "due": i.due.isoformat()} for i in result.assigned],
                    "overridden": list(result.overridden),
                    "findings": [
                        {"tag": f.tag, "problem": f.problem, "untracked": f.untracked} for f in result.findings
                    ],
                    "passed": result.passed,
                }
            )
            + "\n"
        )
    elif not result.passed:
        n = len(result.findings)
        sys.stdout.write(f"{name}: {n} task{'s' if n != 1 else ''} off the deadline-distance ceiling:\n")
        for f in result.findings:
            sys.stdout.write(f"  {f.label} {f.problem}\n")
        sys.stdout.write(
            "Move each to the tier named, and give each Linear issue named a task line; alarm words never raise "
            "the ceiling and a far due date never drops a task. If the due date in the body is wrong, fix the "
            f"date. If a task really belongs where it is, add `{OVERRIDE_FORMAT}` (or `[PROJ-123]` for an issue) "
            "to this run's 🪵 Run notes entry. Then run this again.\n"
        )
    else:
        n = len(result.checked)
        noted = f" ({len(result.overridden)} by a Ceiling override line)" if result.overridden else ""
        tasks = (
            f"all {n} dated task{'s' if n != 1 else ''} within their ceiling"
            if n
            else "no open task has a future due date"
        )
        issues = "" if not result.assigned else "; every dated Linear issue assigned to you has a task line"
        sys.stdout.write(f"{name}: {tasks}{issues}{noted}\n")
    if not result.passed:
        raise typer.Exit(code=1)


@app.command("check-titles")
def cli_check_titles(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
    list_all: bool = typer.Option(
        False,
        "--all",
        help="Read-only inventory instead of the check: every open title over 80 characters, carried or not, "
        "by tag and length with its stale clock. Never prints a title. Exit 0 (2 = cannot read).",
    ),
) -> None:
    """Check task titles and Today's Focus in today's file against *Clean Title, Prose Body, Refs Block*.

    A task title (the bold segment) that is new or changed since the newest
    earlier daily file must be at most 80 characters; a title committed earlier
    today is still new. Of the carried titles over the limit, the 5 longest in
    🔴 Urgent in the baseline (today's file as last committed, else the earlier
    one) are named, so re-running the check after shortening them doesn't name
    the next 5. Other carried ones are left until a run
    touches them for a real reason, since every rewording restarts the item's
    stale clock. Today's Focus holds at most 5 bullets of at most 300
    characters each.
    Run it before committing a briefing or consolidation.
    Exit codes: 0 = all within the limits, 1 = some are not, 2 = cannot check.
    """
    from scout.action_items.prefetched import PrefetchCheckError
    from scout.action_items.titles import TITLE_MAX, check_titles

    name = "check-titles"
    day = _check_day(name, date, data_dir)
    if list_all:
        _list_long_titles(name, day, data_dir, json_out)
        return
    try:
        result = check_titles(data_dir=data_dir, today=day)
    except PrefetchCheckError as e:
        raise _cannot_check(name, e, json_out) from e

    if json_out:
        sys.stdout.write(
            _json.dumps(
                {
                    "checked": result.checked,
                    "long_carried": result.long_carried,
                    "findings": [
                        {"label": f.label, "tag": f.tag, "problem": f.problem, "chars": f.chars, "carried": f.carried}
                        for f in result.findings
                    ],
                    "passed": result.passed,
                }
            )
            + "\n"
        )
    elif not result.passed:
        n = len(result.findings)
        sys.stdout.write(f"{name}: {n} problem{'s' if n != 1 else ''} with titles or Today's Focus:\n")
        for f in result.findings:
            sys.stdout.write(f"  {f.label} {f.problem}\n")
        sys.stdout.write(
            f"Rewrite each title named as a short imperative of at most {TITLE_MAX} characters (about 12 words), "
            "and move the rest into the body after ` — ` or the task's context note: keep every fact, and keep "
            "the [#TAG]. Trim Today's Focus to a bold lead and one sentence per bullet. Then run this again.\n"
        )
    else:
        n_long = result.long_carried
        carried = f"; {count(n_long, 'carried title')} still long, left for a later touch" if n_long else ""
        sys.stdout.write(
            f"{name}: {count(result.checked, 'task title')} and Today's Focus within the limits{carried}\n"
        )
    if not result.passed:
        raise typer.Exit(code=1)


def _list_long_titles(name: str, day: str, data_dir: Path | None, json_out: bool) -> None:
    """`check-titles --all`: tags, lengths and stale clocks only, never a title."""
    from scout.action_items.prefetched import PrefetchCheckError
    from scout.action_items.titles import TITLE_MAX, list_long_titles

    try:
        listing = list_long_titles(data_dir=data_dir, today=day)
    except PrefetchCheckError as e:
        raise _cannot_check(name, e, json_out) from e
    buckets = listing.buckets()
    longest = max((t.chars for t in listing.long), default=0)
    if json_out:
        payload = {
            "date": listing.date.isoformat(),
            "limit": TITLE_MAX,
            "checked": listing.checked,
            "over": len(listing.long),
            "longest": longest,
            "buckets": buckets,
            "items": [
                {
                    "tag": t.tag,
                    "chars": t.chars,
                    "section": t.section,
                    "carried": t.carried,
                    "last_changed": t.last_changed.isoformat(),
                    "archive_due": t.archive_due.isoformat(),
                }
                for t in listing.long
            ],
        }
        sys.stdout.write(_json.dumps(payload, ensure_ascii=False) + "\n")
        return
    bands = ", ".join(f"{label}: {n}" for label, n in buckets.items())
    sys.stdout.write(
        f"{name} --all: {len(listing.long)} of {listing.checked} open titles over {TITLE_MAX} characters"
        f" (longest {longest}; {bands})\n"
    )
    for t in listing.long:
        sys.stdout.write(
            f"  [#{t.tag}] {t.chars} chars · {t.section or '-'} · {'carried' if t.carried else 'new'}"
            f" · unchanged since {t.last_changed} · archives {t.archive_due} if untouched\n"
        )


@app.command("precommit")
def cli_precommit(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to check, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="Pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    mode: str | None = typer.Option(
        None,
        "--mode",
        envvar="SCOUT_MODE",
        help="This run's mode (default: $SCOUT_MODE). A weekend-briefing skips the Linear and Slack checks.",
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """Run every pre-commit check on today's action items, in order, and list what passed and failed.

    In order: tags (every task line has a [#TAG], none on two open tasks),
    checked-rows (checked rows only in ✅ Recently Completed), layout (the fixed
    sections in order, 🪵 Run notes last with at most 3 runs), parents (an open
    parent has two or more open children, no Action:), check-continuity,
    check-review-requests, check-tier-ceiling, check-demotion, check-titles,
    check-linear-delta (Linear connected) and check-red-polls (Slack connected),
    both skipped on a weekend-briefing, and check-size (a warning). A failing
    check's own findings and fix instructions are printed under it. Run it
    before committing a briefing or consolidation. Exit codes: 0 = all passed,
    1 = some failed (fix them, run it again), 2 = none failed but some warned
    or could not run (add the 🪵 Run notes lines it prints, then commit).
    """
    from scout.action_items.precommit import render, run_precommit

    day = _check_day("precommit", date, data_dir)
    report = run_precommit(data_dir=data_dir, day=day, context=context, mode=mode or None)
    if json_out:
        sys.stdout.write(_json.dumps(report.to_json(), ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(render(report))
    if report.exit_code:
        raise typer.Exit(code=report.exit_code)


@app.command("retitle")
def cli_retitle(
    date: str | None = typer.Option(
        None, "--date", help="Day whose file to use, YYYY-MM-DD (default: today; --apply and --undo need today)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    model: str = typer.Option("sonnet", "--model", help="Model the claude CLI proposes titles with."),
    section: list[str] | None = typer.Option(
        None, "--section", help="Only items in this section, by its emoji (e.g. 🔴). Repeatable."
    ),
    skip_within: int = typer.Option(
        7, "--skip-archiving-within", min=0, help="Leave out items the stale archive takes within this many days."
    ),
    refresh: bool = typer.Option(False, "--refresh", help="Ask the model again for every row, not just new ones."),
    apply_sha: str | None = typer.Option(
        None, "--apply", metavar="WORKSHEET_SHA", help="Apply the worksheet the dry run printed this sha for."
    ),
    undo_commit: str | None = typer.Option(
        None, "--undo", metavar="COMMIT", help="Put back the titles a cleanup commit shortened (with --yes)."
    ),
    yes: bool = typer.Option(False, "--yes", help="With --undo: do it. Without, --undo only shows what it would do."),
) -> None:
    """The owner's one-off title cleanup: shorten every open title over 80 characters, keeping each stale clock.

    Run it yourself, in a terminal: it refuses in a scheduled run, without a TTY
    and while a run of the vault is live. The dry run (the default) asks your
    own `claude` login for proposals (API-key variables are removed from its
    environment), checks each against *Clean Title, Prose Body, Refs Block*,
    saves them to `.scout-cache/retitle/<date>.json` (edit any proposal there,
    or set "skip": true, and run the dry run again) and prints a worksheet sha.
    Nothing else is written. `--apply <sha>` then changes only the bold titles
    in today's file, keeps each original word for word in the item's context
    note (`former_title`), records each rewrite in
    `.scout-state/title-rewrites.jsonl` so the 60-day clock is kept, and makes
    one commit with `scripts/git-safe-commit.sh`. Undo it with
    `--undo <commit> --yes`, never `git revert` on a later day: that drops the
    records and restarts every clock from the cleanup day.
    Exit codes: 0 = done, 1 = nothing to apply, 2 = refused or cannot run.
    """
    from scout import paths
    from scout.action_items import retitle
    from scout.action_items.prefetched import PrefetchCheckError
    from scout.errors import DataDirError

    name = "retitle"
    day = _check_day(name, date, data_dir)
    try:
        vault = paths.require_data_dir(data_dir)
        retitle.owner_gate(vault)
        if undo_commit is not None:
            _retitle_undo(vault, day, undo_commit, yes)
            return
        if apply_sha is not None:
            result = retitle.apply(vault=vault, today=day, sha=apply_sha, commit=retitle.git_safe_commit)
            for tag in result.drifted:
                sys.stdout.write(f"  [#{tag}] skipped: changed since the dry run\n")
            if not result.applied:
                sys.stdout.write(f"{name}: nothing applied\n")
                raise typer.Exit(code=1)
            n = len(result.applied)
            sys.stdout.write(
                f"{name}: shortened {n} title{'s' if n != 1 else ''}, clocks kept; committed {result.commit}\n"
                f"Undo with: scoutctl action-items retitle --undo {result.commit} --yes (not git revert)\n"
            )
            return
        sheet = retitle.plan(
            vault=vault,
            today=day,
            proposer=retitle.ask_claude(model),
            sections=tuple(section or ()),
            skip_within=skip_within,
            refresh=refresh,
        )
    except (retitle.RetitleError, PrefetchCheckError, DataDirError) as e:
        sys.stdout.write(f"{name}: {e}\n")
        raise typer.Exit(code=2) from e

    ready = [r for r in sheet.rows if r.ready]
    for r in sheet.rows:
        clock = (
            "touched today, its clock restarts regardless"
            if r.touched_today
            else f"unchanged since {r.last_changed}, archive due {r.archive_due}: kept"
        )
        new = len(r.proposed) if r.proposed is not None else "?"
        sys.stdout.write(f"[#{r.tag}] {r.chars} → {new}  {r.section or '-'}  {clock}\n")
        if r.skip:
            sys.stdout.write(f"    skip: {'yours' if r.skip is True else r.skip}\n")
            continue
        if r.proposed is not None:
            sys.stdout.write(f"    new: {r.proposed}\n")
        for problem in r.problems:
            sys.stdout.write(f"    problem: {problem}\n")
    skipped = sum(1 for r in sheet.rows if r.skip)
    with_problems = len(sheet.rows) - skipped - len(ready)
    sys.stdout.write(
        f"{name}: {len(ready)} to apply, {with_problems} with problems, {skipped} skipped — dry run, nothing changed\n"
        f'Worksheet: {sheet.path} (edit a proposal or set "skip": true, then run this again)\n'
        f"worksheet sha: {sheet.sha}\n"
    )
    if ready:
        sys.stdout.write(f"Apply with: scoutctl action-items retitle --apply {sheet.sha}\n")


def _retitle_undo(vault: Path, day: str, commit_sha: str, yes: bool) -> None:
    from scout.action_items import retitle

    if not yes:
        undo_plan = retitle.plan_undo(vault=vault, today=day, commit_sha=commit_sha)
    else:
        undo_plan, sha = retitle.undo(vault=vault, today=day, commit_sha=commit_sha, commit=retitle.git_safe_commit)
    for tag, (_cur, former) in undo_plan.restore.items():
        note = "its note goes (the cleanup made it)" if tag in undo_plan.delete_notes else "its note's title goes back"
        sys.stdout.write(f"  [#{tag}] back to the original ({len(former)} characters); {note}\n")
    for tag in undo_plan.changed:
        sys.stdout.write(f"  [#{tag}] left alone: changed since the cleanup\n")
    n = len(undo_plan.restore)
    if not yes:
        sys.stdout.write(f"retitle --undo: would restore {count(n, 'title')}; run again with --yes to do it\n")
    else:
        sys.stdout.write(f"retitle --undo: restored {count(n, 'title')}, clocks kept; committed {sha}\n")


@app.command("backfill-prefixes")
def cli_backfill_prefixes(
    path: Path | None = typer.Argument(
        None,
        help="Daily markdown file (default: today). When given, its grandparent is the data dir.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the would-be changes; don't write."),
) -> None:
    """Add `[#XXXX]` prefixes to every open task line that doesn't have one.

    Idempotent: lines that already carry a prefix are left untouched. New
    prefixes are minted via `scout.ids.new_short_prefix` (collision-checked
    against `id-map.json`) and registered into the id-map as part of the
    write. Lets existing vaults adopt the prefix convention without a
    hand-edit pass.
    """
    from scout import paths
    from scout.action_items.backfill import backfill_prefixes

    target = path or paths.action_items_daily_path()
    data_dir = path.parent.parent if path is not None else paths.data_dir()
    added = backfill_prefixes(target=target, data_dir=data_dir, dry_run=dry_run)
    if not added:
        sys.stdout.write("no unprefixed open tasks found\n")
        return
    verb = "would add" if dry_run else "added"
    sys.stdout.write(f"{verb} {count(len(added), 'prefix', 'prefixes')}:\n")
    for line_no, prefix, title in added:
        sys.stdout.write(f"  line {line_no}: [#{prefix}] {title}\n")


@app.command("backfill-context")
def cli_backfill_context(
    snapshot: Path = typer.Option(..., "--from", help="Pre-restructure snapshot of a daily file."),
    daily: Path | None = typer.Option(
        None, "--daily", help="Daily file (default: today). Its grandparent is the data dir."
    ),
    write: bool = typer.Option(False, "--write", help="Write the notes. Without it: dry run."),
) -> None:
    """Restore each open item's context note from a pre-restructure snapshot.

    Writes `action-items/context/<TAG>.md` for every open item in the daily
    file and `action-items/backlog.md` that has no note yet, copying its
    snapshot block verbatim. Never overwrites a note; re-running is a no-op.
    """
    from scout import paths
    from scout.action_items.context_notes import backfill_context

    if not snapshot.exists():
        sys.stderr.write(f"snapshot not found: {snapshot}\n")
        raise typer.Exit(code=2)
    target = daily or paths.action_items_daily_path()
    if not target.exists():
        sys.stderr.write(f"daily file not found: {target}\n")
        raise typer.Exit(code=2)
    data_dir = daily.parent.parent if daily is not None else paths.data_dir()
    report = backfill_context(data_dir=data_dir, snapshot=snapshot, daily=target, write=write)
    verb = "wrote" if write else "would write"
    sys.stdout.write(f"{verb} {count(len(report.to_write), 'note')}; {len(report.existing)} already had one\n")
    if report.missing:
        sys.stdout.write(f"no snapshot entry: {', '.join(report.missing)}\n")
    if report.ambiguous:
        sys.stdout.write(f"ambiguous (several snapshot rows, none with this title): {', '.join(report.ambiguous)}\n")
    if report.over_budget:
        sys.stdout.write("over budget (written in full) — add to scout-config.yaml kb_budgets:\n")
        for tag, size in report.over_budget:
            sys.stdout.write(f"  'action-items/context/{tag}.md': null   # {size} bytes\n")
    if report.long_lines:
        sys.stdout.write(
            f"{count(len(report.long_lines), 'note')} {have(len(report.long_lines))} a line over the kb-lint limit "
            "(blocking `mega-line` "
            "in block mode) — commit the backfill with SCOUT_LINT_OVERRIDE='restore pre-restructure context'\n"
        )


@app.command("watch")
def cli_watch(
    target: str | None = typer.Argument(
        None,
        metavar="[DATE_OR_PATH]",
        help="YYYY-MM-DD for that day's file, an explicit path, or omit for today.",
    ),
    no_color: bool = typer.Option(False, "--no-color", help="Disable ANSI color (auto when stdout is not a TTY)."),
) -> None:
    """Stream changes to today's action items as they happen."""
    import re

    from scout import paths
    from scout.action_items.watch import run_watch_loop

    if target is None:
        target_path = paths.action_items_daily_path()
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", target):
        target_path = paths.action_items_daily_path(date=_dt.date.fromisoformat(target))
    else:
        target_path = Path(target).expanduser().resolve()

    if not target_path.exists():
        raise ActionItemError(f"target does not exist: {target_path}")

    color = not no_color and sys.stdout.isatty()
    run_watch_loop(target_path, color=color)


_DATA_DIR_HELP = "Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."


@app.command("rename-topic")
def cli_rename_topic(
    tag: str = typer.Argument(..., help="The topic's [#TAG] in action-items/topics.md."),
    name: str = typer.Option(..., "--name", help="Your name for the topic; empty clears it."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help=_DATA_DIR_HELP),
) -> None:
    """Set your own name for a topic, kept in action-items/topic-names.md. Scout runs never change it."""
    from scout.action_items.topic_names import rename_topic

    _print_event(rename_topic(tag.removeprefix("#"), name, data_dir=data_dir))


@app.command("dismiss")
def cli_dismiss(
    key: str = typer.Option(..., "--key", help="The entry's URL, or its text when it has none."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help=_DATA_DIR_HELP),
) -> None:
    """Close an Inbox or Loose ends entry for good."""
    from scout.action_items.dismissed import dismiss

    _print_event(dismiss(key, data_dir=data_dir))


def _print_event(event: Event) -> None:
    sys.stdout.write(_json.dumps(dataclasses.asdict(event)) + "\n")
