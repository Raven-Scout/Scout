"""``scoutctl try``: mine the Mac, rank locally, optionally ask Claude, write a seed Scout folder.

Orchestration and terminal rendering only; the sources, ranking, Claude call and folder writer live in their own
modules. Nothing here reads the plugin root: ``try`` has to work from a bare ``uvx`` install.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import NoReturn, TextIO

from scout import config
from scout.first_run import claude, rank
from scout.first_run import look as looks
from scout.first_run.claude import Briefing, ClaudeUnavailable, Entry
from scout.first_run.mine import mine
from scout.first_run.model import Item, MineContext, SourceReport, cannot_list
from scout.first_run.redact import strip_controls
from scout.first_run.write import TargetRefused, TargetState, WriteResult, check_target, target_state, write_vault

SCHEMA_VERSION = 1
DEADLINE_S = 15.0
DRY_RUN_MARKER = "--- dry run: this is exactly what Claude would receive; nothing was sent or written ---"
DRY_RUN_EMPTY = "--- dry run: nothing found, so nothing would be sent to Claude; nothing was written ---"
INSTALLER = "curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash"
GIT_DIRS = ("~/code", "~/src", "~/projects", "~/dev", "~/Developer", "~/GitHub", "~/repos", "~/work")
NOTE_DIRS = ("~/notes", "~/Notes", "~/Documents/Notes", "your Obsidian vaults")
QUESTION = "Send these snippets to Claude for a first briefing? y/N "
DECLINED = "you chose not to send anything"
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
    from_installer: bool = False  # show what would be sent and ask first; setup runs next
    look: Path | None = None  # what an earlier dry run found, used instead of reading this computer (needs as_json)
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
    if report.unreadable:
        blocked = f"couldn't read {', '.join(report.unreadable)}"
        if not report.items:
            return {"sessions": "Claude Code sessions", "git": "Git repos", "notes": "Notes"}[report.name], blocked
        label, found = _source_line(replace(report, unreadable=[]), days)
        return label, f"{found} · {blocked}"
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


def _print_handoff(out: TextIO, *, from_installer: bool) -> None:
    print("\nWhat Scout couldn't see: meetings, email, Slack, tickets.", file=out)
    if from_installer:
        print("Setup is next: it connects them, and Scout keeps this current on a schedule.", file=out)
        return
    print("Connect them and Scout keeps this current on a schedule:", file=out)
    print(f"  {INSTALLER}", file=out)
    print("  (installed but not set up? run: scoutctl setup)", file=out)
    print("  (already set up? run: scoutctl connectors setup)", file=out)


def _json_doc(
    reports: list[SourceReport],
    top: list[tuple[str, list[Item]]],
    briefing: Briefing | None,
    result: WriteResult | None,
    skipped: str | None,
    refused: TargetState | None,
    home: Path,
    write_error: str | None = None,
) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "sources": [
            {"name": r.name, "counts": r.counts, "skipped": r.skipped, "unreadable": r.unreadable} for r in reports
        ],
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
        "kept_briefing": result.kept_briefing if result else False,
        "claude_skipped": skipped,
        "write_error": write_error,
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


class _Stopped(BaseException):
    """The terminal closed or the process was told to stop."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@contextmanager
def _stops_cleanly() -> Iterator[None]:
    """Turn SIGHUP and SIGTERM into an exception, so a running ``claude`` (its own process group) is stopped too."""

    def stop(signum: int, _frame: object) -> NoReturn:
        raise _Stopped(signum)

    old: dict[int, object] = {}
    for sig in (signal.SIGHUP, signal.SIGTERM):
        with suppress(ValueError):  # not the main thread
            if signal.getsignal(sig) is not signal.SIG_IGN:  # nohup: leave it ignored
                old[sig] = signal.signal(sig, stop)
    try:
        yield
    finally:
        for signum, handler in old.items():
            signal.signal(signum, handler)  # type: ignore[arg-type]


def _forget_typing() -> bool:
    """Drop what was typed at the terminal and not read yet; False if that can't be done."""
    try:
        import termios

        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except (AttributeError, ImportError, OSError, ValueError, termios.error):  # AttributeError: stdin is closed
        return False
    return True


def run_try(opts: TryOptions, out: TextIO) -> int:
    try:
        with _stops_cleanly():
            return _run_try(opts, out)
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
    except _Stopped as exc:
        return 128 + exc.signum
    finally:
        if opts.from_installer:  # setup asks next: a key pressed while Claude was working must not answer it
            _forget_typing()


def _said_yes(sent: list[dict[str, str]], out: TextIO) -> bool:
    """Show every snippet in ``sent`` and ask. Only a typed yes counts: Enter, end of input, anything typed before the
    question was shown, or no terminal to ask on all mean no."""
    if sys.stdin is None or not sys.stdin.isatty():
        print("\nThere's no terminal to ask on, so nothing goes to Claude.", file=out)
        return False
    snippets = _count(len(sent), "snippet")
    print(f"\nClaude can turn these {snippets} into a first briefing. All it would get from this computer:", file=out)
    for p in sent:
        print(f"  {p['id']:<4} {p['project']} · {p['kind']} · {p['age']} · {p['text']}", file=out)
    out.flush()
    if not _forget_typing():
        return False  # can't rule out an answer typed before the question
    out.write(f"\n{QUESTION}")
    out.flush()
    try:
        answer = sys.stdin.readline()
    except (OSError, ValueError):
        answer = ""
    if not answer.endswith("\n"):
        print(file=out)
    return answer.strip().lower() in {"y", "yes"}


def _refuse(opts: TryOptions, out: TextIO) -> int:
    """The target can't take a seed folder, so stop before reading or sending anything."""
    if opts.as_json:
        doc = _json_doc([], [], None, None, None, TargetState.FOREIGN, opts.home)
        print(json.dumps(doc, indent=2, ensure_ascii=False), file=out)
        return 1
    shown = _tilde(opts.vault, opts.home)
    if cannot_list(opts.vault) or (os.path.isdir(opts.vault) and not os.access(opts.vault, os.X_OK)):
        why = f"Scout can't open {shown} (permission denied)"
    else:
        why = f"{shown} isn't empty and wasn't made by scoutctl try"
    print(f"{why}, so nothing was read or written.\nPick an empty folder with --vault.", file=out)
    return 1


def _cannot_write(
    opts: TryOptions, exc: TargetRefused, reports: list[SourceReport], out: TextIO, *, before_sending: bool
) -> int:
    """The folder turned out not to take what this run found: say why and fail."""
    shown = _tilde(opts.vault, opts.home)
    nothing = "nothing was sent or written" if before_sending else "nothing was written"
    if exc.blocked is not None:
        blocked = strip_controls(f"{shown}/{exc.blocked}")  # a name in the user's folder: show it, never run it
        why = f"{blocked} is in the way (a file or link of yours where Scout needs a folder), so {nothing}."
        fix = "Move it, or pick an empty folder with --vault."
    else:
        why = f"{shown} isn't empty and wasn't made by scoutctl try, so {nothing}."
        fix = "Pick an empty folder with --vault."
    if opts.as_json:
        doc = _json_doc(reports, [], None, None, None, exc.state, opts.home, why)
        print(json.dumps(doc, indent=2, ensure_ascii=False), file=out)
    else:
        print(f"\n{why}\n{fix}", file=out)
    return 1


def _run_try(opts: TryOptions, out: TextIO) -> int:
    now = opts.now or datetime.now(UTC)
    home = opts.home
    text = not opts.as_json
    saved: looks.Look | None = None
    if opts.look is not None:
        try:
            saved = looks.load(opts.look)
        except looks.LookError as exc:
            print(f"Can't use the saved look: {exc}. Nothing was sent or written.", file=sys.stderr)
            return 2
    if not (opts.no_write or opts.dry_run) and target_state(opts.vault) is TargetState.FOREIGN:
        return _refuse(opts, out)
    ctx = MineContext(
        home=home,
        claude_home=opts.claude_home,
        vault=opts.vault,
        now=now,
        days=opts.days,
        deadline=time.monotonic() + DEADLINE_S,
    )
    if text:
        print("Scout is reading what's already on this computer: no connectors, nothing leaves it yet.\n", file=out)
    mined = saved.mined() if saved else mine(ctx)
    seen_at = saved.now if saved else now  # ages count from when the items were read, so the prompt stays the same
    items = mined.items
    if text:
        _print_sources(mined.reports, opts.days, out)
        print(file=out)
        if items:
            _print_top(items, seen_at, mined.elapsed_s, home, out)
        else:
            _print_nothing_found(home, opts.claude_home, out)

    if opts.dry_run:
        payload = claude.payload(items, seen_at)
        prompt = claude.prompt_text(payload) if payload else None  # with no items, ask() sends nothing at all
        if opts.as_json:
            doc = _json_doc(mined.reports, rank.top_by_project(items, seen_at), None, None, None, None, home)
            doc["dry_run"] = True
            doc["payload"] = payload
            doc["prompt"] = prompt
            doc["look"] = looks.to_doc(looks.Look(seen_at, items, mined.reports))
            print(json.dumps(doc, indent=2, ensure_ascii=False), file=out)
        elif prompt is None:
            print(f"\n{DRY_RUN_EMPTY}", file=out)
        else:
            print(f"\n{DRY_RUN_MARKER}", file=out)
            out.write(prompt)  # byte for byte what ask() writes to claude's stdin
        return 0

    # Resolved before anything is sent: a folder that can't take what was found is reported now, not after Claude.
    tz = config.resolve_timezone(opts.vault if os.path.isfile(opts.vault / "scout-config.yaml") else None)
    if not opts.no_write and target_state(opts.vault) is not TargetState.INSTALLED:
        try:
            check_target(opts.vault, items, now=now, tz=tz)
        except TargetRefused as exc:
            return _cannot_write(opts, exc, mined.reports, out, before_sending=True)

    briefing = saved.briefing if saved else None
    skipped: str | None = None
    sent = claude.payload(items, seen_at)  # what ask() sends: the same items, the same clock, no second scan
    if briefing is not None:
        pass  # Claude wrote it from this same look
    elif not items:
        skipped = "nothing to summarise"
        if text:
            print(f"\nClaude step skipped: {skipped}.", file=out)
    elif opts.from_installer and not opts.local_only and (opts.as_json or not _said_yes(sent, out)):
        skipped = DECLINED
        if text:
            print("Nothing was sent. Here is the local version.", file=out)
    elif not opts.local_only:
        n = _count(len(sent), "short, redacted snippet")
        if opts.from_installer:
            print("\nWriting your briefing with Claude…", file=out)
        else:
            print(
                f"\nAbout to send {n} to Claude for your briefing (--local-only sends nothing; --dry-run shows them)…",
                file=out if text else sys.stderr,
            )
        started = time.monotonic()
        try:
            briefing = opts.ask(items, seen_at)
            if text:
                print(f"  done in {time.monotonic() - started:.0f} s", file=out)
        except ClaudeUnavailable as exc:
            skipped = str(exc)
            if text:
                print(f"Claude step skipped: {skipped.rstrip('.')}. Writing the local briefing.", file=out)
    if briefing is None:
        briefing = claude.local_briefing(items, seen_at)
    items_by_id = {i.id: i for i in items}
    view = _briefing_view(briefing, items_by_id, home)
    if text:
        _print_briefing(view, briefing.by, out)

    result: WriteResult | None = None
    refused: TargetState | None = None
    write_error: str | None = None
    if not opts.no_write:
        try:
            result = write_vault(
                opts.vault,
                briefing,
                items,
                mined.reports,
                now=now,
                tz=tz,
                engine_version=_engine_version(),
                setup_next=saved is not None,
            )
        except TargetRefused as exc:
            if exc.state is not TargetState.INSTALLED:  # it changed while Claude was working
                return _cannot_write(opts, exc, mined.reports, out, before_sending=False)
            refused = exc.state
        except OSError as exc:
            write_error = f"Couldn't write to {_tilde(opts.vault, home)}: {exc.strerror or exc}"
            if text:
                print(write_error, file=out)
                return 1

    if opts.as_json:
        doc = _json_doc(
            mined.reports, rank.top_by_project(items, seen_at), briefing, result, skipped, refused, home, write_error
        )
        doc["briefing"] = view
        if saved:
            by_claude = briefing if briefing.by == "claude" else None
            doc["look"] = looks.to_doc(replace(saved, briefing=by_claude))
        print(json.dumps(doc, indent=2, ensure_ascii=False), file=out)
        return 1 if write_error else 0

    print(file=out)
    vault_shown = _tilde(opts.vault, home)
    if refused is TargetState.INSTALLED:
        print(
            f"You already have Scout set up in {vault_shown}, so this was a preview: nothing was written.\n"
            "To keep a seed folder, point --vault at an empty one.",
            file=out,
        )
    elif result is not None and result.kept_briefing:
        print(f"Claude's briefing from earlier today is still in {vault_shown}; nothing was changed.", file=out)
    elif result is not None:
        for rel in result.written:
            print(f"✅ {vault_shown}/{rel}", file=out)
        for rel in result.kept_edited:
            print(f"✋ {vault_shown}/{rel} (you edited it, so it was left alone)", file=out)
        if not (result.written or result.kept_edited):
            print("Nothing new to write.", file=out)
    else:
        print("--no-write: nothing was written.", file=out)
    _print_handoff(out, from_installer=opts.from_installer)
    return 0
