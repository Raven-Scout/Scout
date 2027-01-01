"""Materialize today's daily action-items file from the most recent prior day.

Daily-file completeness invariant: once ``action-items-<today>.md`` exists it
must contain the full carried-forward item list — never a stub that points at
a previous day's file. Companion surfaces (scout-app, the TUI) render the
daily file as the whole truth, so a pointer makes every open item invisible
until the next briefing rewrites the file. The motivating incident
(mistake-audit Pattern #110): a lightweight auxiliary session was the day's
first writer and created a partial file whose "all other items" section said
"carry forward in full from yesterday — see that file", while the morning
briefing — delayed because the host slept through its slot — took another
half hour to rewrite it; the user opened the app inside that window and saw a
5-item stub instead of ~100 open items.

This module is the deterministic backstop: the newest prior daily file
(looking back up to ``LOOKBACK_DAYS``) carried forward under a fresh date
header and a provisional banner. The body is compacted to an items-only view
(see ``compact``) when that provably preserves every item's status, priority
and details; otherwise it falls back to a verbatim copy of the prior file so
nothing is silently dropped. No LLM involved, idempotent (no-op when today's
file exists), and quiet when there is nothing to do — runner preambles invoke
it best-effort before every session.

Creating the day's file is also when items untouched for 60+ days leave it
and the backlog (``scout.action_items.stale``), and when ``fit`` keeps it to
its budget (``scout.action_items.fit``; it only reports unless
``action_items.fit`` is ``apply``): once a day, before any session reads it.

``archive_old_daily_files`` is the action-items phase's Step 0, which every
run used to do by hand (#931): daily files dated more than
``ARCHIVE_AFTER_DAYS`` days before today move into ``action-items/archive/``.
``scoutctl action-items materialize`` runs it on every call, before the
carry-forward; ``ARCHIVE_AFTER_DAYS`` equals ``LOOKBACK_DAYS``, so it never
moves a file the carry-forward could pick.
"""

from __future__ import annotations

import datetime as _dt
import filecmp
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from scout import paths, safe_write
from scout.action_items.edit_lock import edit_lock
from scout.action_items.parser import parse_lines
from scout.config import pinned_eval_day, resolve_timezone
from scout.errors import ConfigError
from scout.kb.lint_rules import is_diary_heading

if TYPE_CHECKING:
    from scout.action_items.stale import ActivityLedger

LOOKBACK_DAYS = 7
ARCHIVE_AFTER_DAYS = 7  # Step 0: "older than 7 days", by the date in the file name
ARCHIVE_DIR = "archive"
_DAILY_NAME = re.compile(r"^action-items-(\d{4}-\d{2}-\d{2})\.md$")

_BANNER = (
    "**Mechanical carry-forward** — materialized at {now} from "
    "[[action-items-{prev}]] (items carried forward, not re-verified). ⏳ The "
    "next briefing/consolidation rewrites this file in full; until then every "
    "open item below carries as-is so nothing is invisible."
)


_SKIP_BANNER = (
    "\n\n🔴 **Skipped an item-less day** — {skipped} had no checklist items at "
    "all (no `- [ ]` and no `- [x]` lines), so it was not carried forward; "
    "the list above comes from [[action-items-{prev}]] instead. An item-less "
    "file after a non-empty one is a truncated rewrite, not a cleared board — "
    "check {skipped} in git before trusting it."
)

# A checklist item of any state. A board the user genuinely cleared still has
# its `- [x]` lines; a file with none at all lost its item sections.
_CHECKBOX = re.compile(r"^\s*[-*] \[[ xX]\]", re.MULTILINE)


def _has_items(path: Path) -> bool:
    return bool(_CHECKBOX.search(path.read_text(encoding="utf-8")))


def _pick_source(data_dir: Path | None, target_date: _dt.date) -> tuple[_dt.date, Path, list[_dt.date]] | None:
    """Newest prior daily file within LOOKBACK_DAYS that has checklist items.

    Item-less files newer than it are returned as skipped. When no file in the
    window has items, the newest file is used as before (nothing to heal from).
    """
    found: list[tuple[_dt.date, Path]] = []
    for days_back in range(1, LOOKBACK_DAYS + 1):
        prev_date = target_date - _dt.timedelta(days=days_back)
        prev = paths.action_items_daily_path(data_dir, date=prev_date)
        if prev.exists():
            found.append((prev_date, prev))
    if not found:
        return None
    for i, (prev_date, prev) in enumerate(found):
        if _has_items(prev):
            return prev_date, prev, [d for d, _ in found[:i]]
    return found[0][0], found[0][1], []


def _human_date(d: _dt.date) -> str:
    # Avoid strftime's platform-dependent no-pad flag (%-d vs %#d).
    return f"{d.strftime('%A')}, {d.strftime('%b')} {d.day}, {d.year}"


def _carry_body(prev_file: Path) -> str:
    """Previous file's content minus its H1 and, if present, the bold
    "**<session>** — Last updated …" header line that conventionally follows."""
    lines = prev_file.read_text(encoding="utf-8").removeprefix("\ufeff").splitlines(keepends=True)
    if not lines or not lines[0].startswith("# "):
        return "".join(lines)
    skip = 1
    if len(lines) > 1 and lines[1].lstrip().startswith("**"):
        skip = 2
    return "".join(lines[skip:])


_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_WEEKDAYS = "Mon|Tue|Tues|Wed|Weds|Thu|Thur|Thurs|Fri|Sat|Sun"
# A day label in an H2: "(Saturday Oct 17)", "— Sat Oct 17, 2026", "— Oct 17".
_DAY_LABEL = re.compile(
    rf"(?:\b(?:{_WEEKDAYS})[a-z]*\.?,?\s+)?"
    rf"\b(?:{_MONTHS})[a-z]*\.?\s+\d{{1,2}}(?:,?\s+20\d{{2}})?\b"
)
# A date introduced by one of these is a window boundary or a provenance stamp,
# not the section's own day: "(since May 3 …)", "From chrome sweep (Wed Sep 9 …".
_WINDOW_PREP = re.compile(
    r"\b(?:since|from|between|through|until|as of|after|before|window|vs\.?)\b",
    re.IGNORECASE,
)
_CARRIED_MARK = " — ⚠️ carried from {prev}, not re-verified"
_MONTH_NUMBER = {n: i for i, n in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}


def _mark_carried_day_headings(body: str, prev_date: _dt.date) -> str:
    """Annotate every ``## `` heading that names the *previous* file's day.

    The carry-forward re-dates the H1 and writes a fresh banner; until now that
    was the whole of it, so a heading like ``## 📅 Today's Meetings (Saturday
    Oct 17)`` travelled verbatim into Sunday's file and asserted the wrong day
    one screen below a correct title. Measured over one vault: 39 of 193 daily
    files carried at least one such heading.

    We deliberately **mark** rather than re-date. The content under the heading
    is still yesterday's — re-dating the label would make a visible staleness
    invisible, which is strictly worse than the defect. The mark says the same
    thing the banner already says about the body, at the place a reader is
    actually looking.
    """
    out = []
    for line in body.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        if not stripped.startswith("## ") or _CARRIED_MARK.split("{")[0] in stripped:
            out.append(line)
            continue
        hit = None
        for m in _DAY_LABEL.finditer(stripped):
            if _WINDOW_PREP.search(stripped[: m.start()]):
                continue
            hit = m
            break
        if hit and _names_date(hit.group(0), prev_date):
            nl = "\n" if line.endswith("\n") else ""
            out.append(stripped + _CARRIED_MARK.format(prev=prev_date.isoformat()) + nl)
        else:
            out.append(line)
    return "".join(out)


def _names_date(label: str, when: _dt.date) -> bool:
    """Does this free-text day label resolve to ``when``?

    The year is optional in house style, so an absent year is taken from
    ``when`` — inside a dated daily file that is never ambiguous.
    """
    m = re.search(rf"\b({_MONTHS})[a-z]*\.?\s+(\d{{1,2}})(?:,?\s+(20\d{{2}}))?", label)
    if not m:
        return False
    mon = _MONTH_NUMBER.get(m.group(1)[:3].title())
    if not mon:
        return False
    try:
        return _dt.date(int(m.group(3)) if m.group(3) else when.year, mon, int(m.group(2))) == when
    except ValueError:
        return False


_H2 = re.compile(r"^##\s")
_H3 = re.compile(r"^###\s")
_H4PLUS = re.compile(r"^#{4,}\s")
_TOP_BULLET = re.compile(r"^-\s")


# A task row however it is written: `*`, `+` and numbers are tasks too.
_TASK_ROW = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[[ xX]\]")
_FENCE = re.compile(r"^\s*(?:```|~~~)[^`]*$")


def _code_lines(lines: list[str]) -> set[int]:
    """The lines of every code block that is closed. One left open is not code here, or every task below it would be:
    an indented one ends with its task, and another opening line inside one means the first was never closed."""
    code: set[int] = set()
    start: int | None = None
    for i, line in enumerate(lines):
        if start is not None and line.strip() and lines[start][:1].isspace() and not line[:1].isspace():
            start = None
        if not _FENCE.match(line):
            continue
        if start is not None and not line.strip().strip("`~"):
            code.update(range(start, i + 1))
            start = None
        else:
            start = i
    return code


def _comment_end(lines: list[str], i: int) -> int | None:
    """The last line of a comment of several lines that opens on line ``i`` and holds a list, else None."""
    if "<!--" not in lines[i] or "-->" in lines[i].split("<!--", 1)[1]:
        return None
    end = next((j for j in range(i + 1, len(lines)) if "-->" in lines[j]), None)
    if end is None or not any(_TOP_BULLET.match(x) or _TASK_ROW.match(x) for x in lines[i : end + 1]):
        return None
    return end


def compact(body: str) -> str:
    """Items-only view of a daily file body (spec §3.6): headings that directly
    hold items, the items, and their indented children (comments included).
    A comment that holds a list stays whole: its rows are not live.
    Run narration, tables, digests and prose are dropped — git keeps them."""
    out: list[str] = []
    pending: list[str] = []
    in_item = False
    lines = body.splitlines()
    code = _code_lines(lines)

    def flush() -> None:
        for h in pending:
            if out:
                out.append("")
            out.append(h)
        pending.clear()

    comment_end = -1
    for i, line in enumerate(lines):
        if i <= comment_end:
            out.append(line)
            continue
        if i in code:
            if line.strip() and not line[:1].isspace():
                in_item = False
            elif in_item:  # a task's own code block
                out.append(line)
            continue
        if (end := _comment_end(lines, i)) is not None:
            comment_end = end
            flush()
            out.append(line)
            in_item = in_item and line[:1].isspace()
            continue
        if _H4PLUS.match(line):
            in_item = False
            continue
        if _H3.match(line):
            in_item = False
            if not is_diary_heading(line):
                pending[:] = [p for p in pending if _H2.match(p)] + [line]
            continue
        if _H2.match(line):
            in_item = False
            # A run-diary H2 is narration: drop the heading (its items follow
            # the previous section; the signature check guards their status).
            pending[:] = [] if is_diary_heading(line) else [line]
            continue
        if _TOP_BULLET.match(line) or (_TASK_ROW.match(line) and not line[:1].isspace()):
            flush()
            out.append(line)
            in_item = True
            continue
        if in_item and line.strip() and line[:1].isspace():
            out.append(line)
            continue
        if line.strip():
            in_item = False
    return "\n".join(out) + ("\n" if out else "")


def _signature(body: str) -> list[tuple[str, str, str, str, tuple[str, ...]]]:
    # The parsed section is part of an item's identity: a compaction that
    # re-homes an item under a different heading falls back to verbatim.
    return sorted(
        (i.raw_line.strip(), i.status, i.priority, i.section, tuple(i.details)) for i in parse_lines(body.splitlines())
    )


_ROW_TAG = re.compile(r"\[#([A-Za-z0-9]+)\]")


def _task_rows(body: str) -> tuple[int, list[str], set[str]]:
    """How many task rows ``body`` has, the tags of its live tasks, and the tags found only in a code block.
    ``_signature`` misses what the parser skips: a ``* [ ]`` row, rows after a code fence nobody closed, rows inside
    a comment. A row in a closed code block is an example or a copy, which the shortened file leaves out. One whose
    tag is nowhere else is a task: a fence nobody closed runs on to the next block, and takes the tasks between."""
    from scout.action_items.stale import task_blocks

    lines = body.splitlines()
    code = _code_lines(lines)
    rows = [(i, line) for i, line in enumerate(lines) if _TASK_ROW.match(line)]
    tags: dict[bool, set[str]] = {True: set(), False: set()}  # by whether the row is in a code block
    for i, line in rows:
        tags[i in code].update(_ROW_TAG.findall(line)[:1])
    live = sorted(b.tag for b in task_blocks(lines))
    return sum(1 for i, _ in rows if i not in code), live, tags[True] - tags[False]


# How long the day's file waits for another edit to finish. Longer than an edit does, since nothing else makes the
# file, and well inside the 60 s the runner gives the whole step (`materialize_daily_file` in scout-config.yaml).
_WAIT_SECONDS = 30.0


def _caught_up_ledger(data_dir: Path | None, today: _dt.date) -> ActivityLedger | None:
    """The stale archive's ledger, replayed up to ``today``: read before the edit lock is taken, since the first
    replay reads every daily file there is. None when it fails, and then nothing is archived."""
    from scout.action_items import stale

    try:
        vault = paths.data_dir() if data_dir is None else data_dir
        ledger = stale.ActivityLedger.load(vault)
        ledger.catch_up(vault, before=today)
    except Exception:  # noqa: BLE001 — housekeeping must never block the copy
        return None
    return ledger


def _archive_stale(data_dir: Path | None, today: _dt.date, body: str, ledger: ActivityLedger | None) -> tuple[str, str]:
    """Move items untouched for STALE_AFTER_DAYS out of the carried body.

    Returns the body to write and a banner suffix naming what moved. Once a
    day is the right cadence: this runs only when the day's file is created.
    Best-effort — any failure carries the body verbatim, because the
    completeness backstop must never be blocked by housekeeping.
    """
    from scout.action_items import stale

    if ledger is None:
        return body, ""
    try:
        vault = paths.data_dir() if data_dir is None else data_dir
        result = stale.split_stale(body.splitlines(), ledger, today=today)
        daily_tags = frozenset(b.tag for b in stale.task_blocks(body.splitlines()))
        backlog = stale.split_backlog(vault, ledger, today=today, skip=daily_tags)
        archived = result.archived + (backlog[1].archived if backlog else [])
        archive = stale.write_archive(vault, today, archived) if archived else None
        if backlog and backlog[1].archived:
            stale.write_lines_like(stale.backlog_path(vault), backlog[0], backlog[1].lines)
        ledger.save()
    except Exception:  # noqa: BLE001 — housekeeping must never block the copy
        return body, ""
    if archive is None:
        return body, ""
    count = len(archived)
    noun = "item" if count == 1 else "items"
    note = f" 🗄️ {count} {noun} untouched for {stale.STALE_AFTER_DAYS}+ days auto-archived → [[archive/{archive.stem}]]."
    trailing = "\n" if body.endswith("\n") else ""
    return "\n".join(result.lines) + trailing, note


def _drop_dismissed(data_dir: Path | None, body: str) -> str:
    """The body without Inbox and Loose ends entries the user dismissed.
    Best-effort, like the archive: a failure carries the body verbatim."""
    from scout.action_items.dismissed import dismissed_keys
    from scout.action_items.side_entries import drop_dismissed

    try:
        dismissed = set(dismissed_keys(data_dir))
    except Exception:  # noqa: BLE001 — housekeeping must never block the copy
        return body
    lines = body.splitlines()
    kept = drop_dismissed(lines, dismissed)
    if len(kept) == len(lines):
        return body
    trailing = "\n" if body.endswith("\n") else ""
    return "\n".join(kept) + trailing


def _record_red_carried(data_dir: Path | None, today: _dt.date, content: str, now: _dt.datetime) -> None:
    """Note the 🔴 items nobody has touched for 3+ days (changes map noise signal).
    Best-effort: the day's file is already written, and this must never change the result or raise."""
    try:
        from scout.changes import carried

        vault = paths.data_dir() if data_dir is None else data_dir
        carried.record_red_carried(vault, content.splitlines(), today=today, now=now, env=os.environ)
    except Exception:  # noqa: BLE001 - housekeeping must never block the copy
        pass


def _fit(data_dir: Path | None, day: _dt.date) -> None:
    """Keep the new file to its budget (or only report, per ``action_items.fit``).
    Best-effort, like the archive: the file already exists complete. A failure
    is said on stderr (the run log) and recorded in the fit report, never swallowed."""
    import sys

    from scout.action_items import fit as fit_module

    try:
        fit_module.fit(data_dir=data_dir, date=day)
    except Exception as e:  # noqa: BLE001 — housekeeping must never block the copy
        sys.stderr.write(
            f"materialize: action-items fit failed ({type(e).__name__}: {e}); the day's file is complete\n"
        )
        fit_module.write_error_report(data_dir, day=day, error=e)


@dataclass
class DailyArchive:
    """What :func:`archive_old_daily_files` did: file names moved, and file names it left where they were
    because ``archive/`` already holds a file of that name (it never overwrites) or the move failed."""

    moved: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    error: str = ""


def archive_old_daily_files(data_dir: Path | None, today: _dt.date) -> DailyArchive:
    """Move each ``action-items/action-items-YYYY-MM-DD.md`` dated more than ``ARCHIVE_AFTER_DAYS`` days
    before ``today`` into ``action-items/archive/``, creating the folder when it is missing.

    Only regular files whose name is exactly a daily file's are moved; a symlink, a future-dated file and
    anything else stay. It never overwrites: a name ``archive/`` already holds is kept in place and
    listed in ``kept``, unless that file is this one (a hard link) or holds the same bytes, the trace of
    an earlier move cut short: then the copy here is removed. Running it again moves nothing more
    (idempotent). Never raises: a failure is
    said in ``error``, and a file it could not move stays where it was.
    """
    result = DailyArchive()
    try:
        folder = paths.action_items_dir(data_dir)
        if not folder.is_dir() or folder.is_symlink():
            return result
        cutoff = today - _dt.timedelta(days=ARCHIVE_AFTER_DAYS)
        due: list[Path] = []
        for path in folder.iterdir():
            m = _DAILY_NAME.match(path.name)
            if not m or path.is_symlink() or not path.is_file():
                continue
            try:
                day = _dt.date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if day < cutoff:
                due.append(path)
        if not due:
            return result
        archive = folder / ARCHIVE_DIR
        if archive.is_symlink() or (archive.exists() and not archive.is_dir()):
            result.error = f"{archive} is not a folder: nothing moved"
            result.kept = sorted(p.name for p in due)
            return result
        archive.mkdir(exist_ok=True)
        for path in sorted(due):
            if _move_no_clobber(path, archive / path.name):
                result.moved.append(path.name)
            else:
                result.kept.append(path.name)
    except OSError as e:
        result.error = f"{type(e).__name__}: {e}"
    return result


def _move_no_clobber(src: Path, dst: Path) -> bool:
    """Move ``src`` to ``dst`` unless ``dst`` exists. A hard link then an unlink, so an existing ``dst``
    is never replaced, even by a file that appears between a check and the move."""
    try:
        os.link(src, dst)
    except FileExistsError:
        # An earlier move that linked but never unlinked leaves the same file (or the same bytes) in
        # both places: finish that move instead of warning about it on every run.
        try:
            if _same_file(src, dst):
                os.unlink(src)
                return True
        except OSError:
            pass
        return False
    except OSError:
        # No hard links here (some network or FAT volumes): check, then rename. Never replace.
        if dst.exists() or dst.is_symlink():
            return False
        try:
            os.rename(src, dst)
        except OSError:
            return False
        return True
    try:
        os.unlink(src)
    except OSError:
        os.unlink(dst)  # keep one copy, where it was
        return False
    return True


def _same_file(src: Path, dst: Path) -> bool:
    """Is ``dst`` a regular file that is ``src`` itself (a hard link) or holds exactly its bytes?"""
    if dst.is_symlink() or not dst.is_file():
        return False
    if os.path.samefile(src, dst):
        return True
    if src.stat().st_size != dst.stat().st_size:
        return False
    return filecmp.cmp(src, dst, shallow=False)


def target_day(data_dir: Path | None, date: _dt.date | None = None) -> tuple[_dt.date, _dt.datetime]:
    """(the day ``materialize`` works on, now in the vault's zone): ``date``, else the eval's pinned day,
    else today in the configured timezone."""
    # resolve_timezone never raises — the backstop must never block a run
    # over a config problem (fallback lives inside the resolver; #207).
    tz = resolve_timezone(data_dir)
    now = _dt.datetime.now(tz)
    try:
        pinned = pinned_eval_day()  # EVAL-ONLY pinned day (config.EVAL_TODAY_ENV); None on real vaults
    except ConfigError:
        pinned = None  # never block a run over config
    return date or pinned or now.date(), now


def materialize(
    data_dir: Path | None = None,
    date: _dt.date | None = None,
) -> Path | None:
    """Ensure the daily file for ``date`` (default: today in the configured
    timezone) exists and is complete.

    Returns the created path, or None when there was nothing to do (the file
    already exists, or no prior daily file exists within LOOKBACK_DAYS).
    """
    target_date, now = target_day(data_dir, date)
    target = paths.action_items_daily_path(data_dir, date=target_date)

    if target.exists():
        return None
    if not target.parent.is_dir():
        return None

    ledger = _caught_up_ledger(data_dir, target_date)
    with edit_lock(target.parent, wait=_WAIT_SECONDS):
        # Again, now that nothing else is writing: another run may have made the file, and an edit may be in it.
        content = None if target.exists() else _write_day(data_dir, target_date, target, now, ledger)
    if content is None:
        return None
    _record_red_carried(data_dir, target_date, content, now)
    _fit(data_dir, target_date)
    return target


def _write_day(
    data_dir: Path | None,
    target_date: _dt.date,
    target: Path,
    now: _dt.datetime,
    ledger: ActivityLedger | None,
) -> str | None:
    """Write ``target`` from the last good day and return its text, or None when there is no day to carry."""
    picked = _pick_source(data_dir, target_date)
    if picked is not None:
        prev_date, prev, skipped = picked
        banner = _BANNER.format(
            now=now.strftime("%H:%M %Z"),
            prev=prev_date.isoformat(),
        )
        if skipped:
            # Pattern #277: verbatim carry of a truncated file makes the
            # accident tomorrow's baseline. Self-heal from the last good day,
            # and say so in the file, because the session reading it needs to know.
            banner += _SKIP_BANNER.format(
                skipped=", ".join(d.isoformat() for d in skipped),
                prev=prev_date.isoformat(),
            )
        body = _carry_body(prev)
        # Before anything reshapes the body: a `## ` heading that names the day
        # we are carrying *from* is about to travel into a file dated something
        # else. Mark it; never re-date it (see _mark_carried_day_headings).
        body = _mark_carried_day_headings(body, prev_date)
        # Archive before compacting: the ledger fingerprinted the prior file as
        # written, and compaction drops whatever headings the archive emptied.
        body, archived_note = _archive_stale(data_dir, target_date, body, ledger)
        body = _drop_dismissed(data_dir, body)
        compacted = compact(body)
        if _signature(compacted) == _signature(body) and _task_rows(compacted) == _task_rows(body):
            body = "\n" + compacted
        content = f"# Action Items — {_human_date(target_date)}\n{banner}{archived_note}\n{body}"
        safe_write.atomic_write_text(target, content)
        return content

    return None
