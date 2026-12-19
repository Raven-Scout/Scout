"""``scoutctl try``: mine the Mac, rank locally, optionally ask Claude, write a seed Scout folder.

Orchestration and terminal rendering only; the sources, ranking, Claude call and folder writer live in their own
modules. Nothing here reads the plugin root: ``try`` has to work from a bare ``uvx`` install.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import TextIO

from scout import config
from scout.first_run import claude, rank
from scout.first_run.claude import Briefing, ClaudeUnavailable, Entry
from scout.first_run.mine import mine
from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.write import TargetRefused, TargetState, WriteResult, write_vault

SCHEMA_VERSION = 1
DEADLINE_S = 15.0
DRY_RUN_MARKER = "--- dry run: this is exactly what Claude would receive; nothing was sent or written ---"
DRY_RUN_EMPTY = "--- dry run: nothing found, so nothing would be sent to Claude; nothing was written ---"
INSTALLER = "curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash"
GIT_DIRS = ("~/code", "~/src", "~/projects", "~/dev", "~/Developer", "~/GitHub", "~/repos", "~/work")
NOTE_DIRS = ("~/notes", "~/Notes", "~/Documents/Notes", "your Obsidian vaults")
LABEL_WIDTH = 24
SESSION_KINDS = frozenset({"session_open", "session_ask"})


@dataclass
class TryOptions:
    vault: Path
    home: Path
    claude_home: Path
    days: int = 14
    local_only: bool = False
    dry_run: bool = False
    no_write: bool = False
    as_json: bool = False
    now: datetime | None = None
    ask: Callable[..., Briefing] = field(default=claude.ask)


def _tilde(path: str | Path, home: Path) -> str:
    text = str(path)
    prefix = str(home)
    if text == prefix:
        return "~"
    return "~" + text[len(prefix) :] if text.startswith(prefix + "/") else text


def _age(at: datetime, now: datetime) -> str:
    hours = max(0.0, (now - at).total_seconds() / 3600)
    return f"{max(1, int(hours))} h ago" if hours < 24 else f"{int(hours // 24)} d ago"


def _engine_version() -> str:
    try:
        return metadata.version("scout-engine")
    except metadata.PackageNotFoundError:
        return "unknown"


def _count(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else plural or word + 's'}"


def _source_line(report: SourceReport, days: int) -> tuple[str, str]:
    c = report.counts
    if report.skipped:
        label = {"sessions": "Claude Code sessions", "git": "Git repos", "notes": "Notes"}[report.name]
        return label, f"skipped: {report.skipped}"
    if report.name == "sessions":
        n, p = c.get("sessions", 0), c.get("projects", 0)
        return "Claude Code sessions", f"{n} in the last {days} days, across {_count(p, 'project')}"
    if report.name == "git":
        return "Git repos", (
            f"{c.get('repos', 0)} committed to in the last 30 days · {c.get('todos', 0)} new TODO/FIXME · "
            f"{_count(c.get('branches', 0), 'open branch', 'open branches')}"
        )
    return (
        "Notes",
        f"{_count(c.get('folders', 0), 'folder')}, {_count(c.get('files', 0), 'file')} · "
        f"{_count(c.get('items', 0), 'open item')} (checkboxes, TODO lines)",
    )


def _print_sources(reports: list[SourceReport], days: int, out: TextIO) -> None:
    for report in reports:
        label, text = _source_line(report, days)
        print(f"  {label:<{LABEL_WIDTH}}{text}", file=out)


def _print_top(items: list[Item], now: datetime, elapsed: float, home: Path, out: TextIO) -> None:
    groups = rank.top_by_project(items, now)
    print(f"Top of your list (local ranking, {elapsed:.1f} s)", file=out)
    for name, group in groups:
        for n, item in enumerate(group):
            lead = f"  {name:<14}" if n == 0 else " " * 16
            age = _age(item.at, now)
            if item.kind in SESSION_KINDS:  # the ref repeats the prompt, so say where it came from instead
                asked = f", asked {item.repeats}×" if item.repeats > 1 else ""
                print(f'{lead}▸ "{item.text}" (session, {age}{asked})', file=out)
            else:
                print(f"{lead}▸ {item.text} ({_tilde(item.ref, home)}, {age})", file=out)


def _print_nothing_found(home: Path, claude_home: Path, out: TextIO) -> None:
    print("  Nothing to rank yet. Scout looked in:", file=out)
    print(f"    sessions  {_tilde(claude_home / 'projects', home)}", file=out)
    print(f"    git       {', '.join(GIT_DIRS)} (and the repos your sessions ran in)", file=out)
    print(f"    notes     {', '.join(NOTE_DIRS)}", file=out)


def _print_handoff(out: TextIO) -> None:
    print("\nWhat Scout couldn't see: meetings, email, Slack, tickets.", file=out)
    print("Connect them and Scout keeps this current on a schedule:", file=out)
    print(f"  {INSTALLER}", file=out)
    print("  (already installed? run: scoutctl setup)", file=out)


def _json_doc(
    reports: list[SourceReport],
    top: list[tuple[str, list[Item]]],
    briefing: Briefing | None,
    result: WriteResult | None,
    skipped: str | None,
    refused: TargetState | None,
    home: Path,
) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "sources": [{"name": r.name, "counts": r.counts, "skipped": r.skipped} for r in reports],
        "top": [
            {
                "project": name,
                "items": [
                    {"id": i.id, "kind": i.kind, "text": i.text, "ref": _tilde(i.ref, home), "at": i.at.isoformat()}
                    for i in group
                ],
            }
            for name, group in top
        ],
        "briefing_by": briefing.by if briefing else None,
        "written": list(result.written) if result else [],
        "kept_edited": list(result.kept_edited) if result else [],
        "claude_skipped": skipped,
        "write_refused": refused.value if refused else None,
    }


def _briefing_view(briefing: Briefing, items_by_id: dict[str, Item], home: Path) -> dict[str, list[dict[str, object]]]:
    def entries(group: list[Entry]) -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        for e in group:
            refs: list[str] = []
            for iid in e.item_ids:
                item = items_by_id.get(iid)
                ref = _tilde(item.ref, home) if item else ""
                if ref and ref not in refs:
                    refs.append(ref)
            out.append({"title": e.title, "body": e.body, "refs": refs})
        return out

    return {"focus": entries(briefing.focus), "todo": entries(briefing.todo), "watching": entries(briefing.watching)}


def _print_briefing(view: dict[str, list[dict[str, object]]], by: str, out: TextIO) -> None:
    who = "written by Claude" if by == "claude" else "the local ranking, no model involved"
    print(f"\nYour briefing ({who})", file=out)
    for heading, key in (("Today's focus", "focus"), ("To do", "todo"), ("Watching", "watching")):
        if not view[key]:
            continue
        print(f"  {heading}", file=out)
        for e in view[key]:
            body = f": {e['body']}" if e["body"] else ""
            print(f"    - {e['title']}{body}", file=out)
            if e["refs"]:
                print(f"      {' · '.join(str(r) for r in e['refs'])}", file=out)  # type: ignore[attr-defined]


def run_try(opts: TryOptions, out: TextIO) -> int:
    try:
        return _run_try(opts, out)
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130


def _run_try(opts: TryOptions, out: TextIO) -> int:
    now = opts.now or datetime.now(UTC)
    home = opts.home
    text = not opts.as_json
    ctx = MineContext(
        home=home,
        claude_home=opts.claude_home,
        vault=opts.vault,
        now=now,
        days=opts.days,
        deadline=time.monotonic() + DEADLINE_S,
    )
    if text:
        print("Scout is reading what's already on this Mac: no connectors, nothing leaves it yet.\n", file=out)
    mined = mine(ctx)
    items = mined.items
    if text:
        _print_sources(mined.reports, opts.days, out)
        print(file=out)
        if items:
            _print_top(items, now, mined.elapsed_s, home, out)
        else:
            _print_nothing_found(home, opts.claude_home, out)

    if opts.dry_run:
        payload = claude.payload(items, now)
        prompt = claude.prompt_text(payload) if payload else None  # with no items, ask() sends nothing at all
        if opts.as_json:
            doc = _json_doc(mined.reports, rank.top_by_project(items, now), None, None, None, None, home)
            doc["dry_run"] = True
            doc["payload"] = payload
            doc["prompt"] = prompt
            print(json.dumps(doc, indent=2, ensure_ascii=False), file=out)
        elif prompt is None:
            print(f"\n{DRY_RUN_EMPTY}", file=out)
        else:
            print(f"\n{DRY_RUN_MARKER}", file=out)
            out.write(prompt)  # byte for byte what ask() writes to claude's stdin
        return 0

    briefing: Briefing | None = None
    skipped: str | None = None
    if not items:
        skipped = "nothing to summarise"
        if text:
            print(f"\nClaude step skipped: {skipped}.", file=out)
    elif not opts.local_only:
        if text:
            print("\nWriting your briefing with Claude (short, redacted snippets; --local-only skips this)…", file=out)
        started = time.monotonic()
        try:
            briefing = opts.ask(items, now)
            if text:
                print(f"  done in {time.monotonic() - started:.0f} s", file=out)
        except ClaudeUnavailable as exc:
            skipped = str(exc)
            if text:
                print(f"Claude step skipped: {skipped.rstrip('.')}. Writing the local briefing.", file=out)
    if briefing is None:
        briefing = claude.local_briefing(items, now)
    items_by_id = {i.id: i for i in items}
    view = _briefing_view(briefing, items_by_id, home)
    if text:
        _print_briefing(view, briefing.by, out)

    result: WriteResult | None = None
    refused: TargetState | None = None
    if not opts.no_write:
        tz = config.resolve_timezone(opts.vault if (opts.vault / "scout-config.yaml").is_file() else None)
        try:
            result = write_vault(
                opts.vault, briefing, items, mined.reports, now=now, tz=tz, engine_version=_engine_version()
            )
        except TargetRefused as exc:
            refused = exc.state
        except OSError as exc:
            print(
                f"Couldn't write to {_tilde(opts.vault, home)}: {exc.strerror or exc}",
                file=sys.stderr if opts.as_json else out,
            )
            return 1

    if opts.as_json:
        doc = _json_doc(mined.reports, rank.top_by_project(items, now), briefing, result, skipped, refused, home)
        doc["briefing"] = view
        print(json.dumps(doc, indent=2, ensure_ascii=False), file=out)
        return 0

    print(file=out)
    vault_shown = _tilde(opts.vault, home)
    if refused is TargetState.INSTALLED:
        print(
            f"You already have Scout set up in {vault_shown}, so this was a preview: nothing was written.\n"
            "To keep a seed folder, point --vault at an empty one.",
            file=out,
        )
    elif refused is not None:
        print(
            f"{vault_shown} isn't empty and wasn't made by scoutctl try, so nothing was written.\n"
            "Pick an empty folder with --vault.",
            file=out,
        )
    elif result is not None:
        for rel in result.written:
            print(f"✅ {vault_shown}/{rel}", file=out)
        for rel in result.kept_edited:
            print(f"✋ {vault_shown}/{rel} (you edited it, so it was left alone)", file=out)
        if not result.written and not result.kept_edited:
            print("Nothing new to write.", file=out)
    else:
        print("--no-write: nothing was written.", file=out)
    _print_handoff(out)
    return 0
