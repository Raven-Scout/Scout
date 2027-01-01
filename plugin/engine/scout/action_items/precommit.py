"""``scoutctl action-items precommit``: every deterministic pre-commit check on today's action items (#931).

``phases/core/action-items.md`` used to tell a briefing or consolidation to run eight ``check-*``
commands one by one, each with its own exit-code handling, plus two shell greps (task lines
without a ``[#TAG]``, checked rows outside ✅ Recently Completed). This runs them all, in one
order, and prints one pass/fail list, so the phase says "run it and fix what it reports".

The ``check-*`` commands are called in-process, through their own CLI functions, so their
findings, fix instructions and exit codes are exactly what they print alone. The two greps are
implemented here (:func:`tag_problems`, :func:`checked_row_problems`), and so are two format rules
the phase used to spell out for the model to keep by hand (:func:`layout_problems`,
:func:`parent_problems`), and three checks on what a run must not lose or bring back: ``closures`` and
``carried-lines`` (:mod:`scout.action_items.carried`) and ``dismissed`` (:func:`dismissed_problems`).

Exit codes: 0 = every check passed (or does not apply), 1 = at least one failed (fix what it
names and run this again), 2 = none failed, but a check warned or could not run (add the
🪵 Run notes lines it prints, then commit).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import io
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

PASS, FAIL, WARN, ERROR, SKIPPED = "pass", "fail", "warn", "error", "skipped"
_MARK = {PASS: "pass", FAIL: "FAIL", WARN: "warn", ERROR: "could not run", SKIPPED: "skip"}

# The one briefing that runs neither connector check (phases/core/00-run-modes.md).
WEEKEND_MODE = "weekend-briefing"

_TASK_LINE = re.compile(r"^\s*- \[[ xX]\] ")
_OPEN_LINE = re.compile(r"^\s*- \[ \] ")
_DONE_LINE = re.compile(r"^\s*- \[[xX]\]")
_H2 = re.compile(r"^##\s+(.*)")
_KEPT = "kept intentionally"
_CANNOT = re.compile(r"cannot check — (.*)$")
_RUN_ENTRY = re.compile(r"^- \*\*\d{4}-\d{2}-\d{2}\b")  # `- **YYYY-MM-DD HH:MM tz** (mode) — …`
_PARENT = re.compile(r"^\s+- Parent:\s*\[?#([A-Z0-9]{2,8})\b")
_ACTION = re.compile(r"^\s+- Action:")

# *Action Items File Format*: the fixed sections by their leading emoji, in order. 🪵 Run notes is last.
SECTION_ORDER: tuple[tuple[str, str], ...] = (
    ("💡", "💡 Today's Focus"),
    ("🔴", "🔴 Urgent"),
    ("🟡", "🟡 To Do"),
    ("🟢", "🟢 Watching"),
    ("🅿", "🅿️ Parked"),
    ("📅", "📅 Meetings"),
    ("✅", "✅ Recently Completed"),
    ("📋", "📋 Scout Digest"),
    ("🪵", "🪵 Run notes"),
)
RUN_NOTES_KEEP = 3
# A fixed section written without its emoji: the app and the checks know the sections by it, so every task under
# such a heading is in no section. Only the whole name counts: `## Urgent care visit` is the user's own section.
_BARE_SECTION = {
    name.lower(): proper
    for name, proper in (
        ("Today's Focus", "💡 Today's Focus"),
        ("Urgent", "🔴 Urgent"),
        ("To Do", "🟡 To Do"),
        ("Watching", "🟢 Watching"),
        ("Parked", "🅿️ Parked"),
        ("Recently Completed", "✅ Recently Completed"),
        ("Scout Digest", "📋 Scout Digest"),
        ("Run notes", "🪵 Run notes"),
        ("Run notes & connector availability", "🪵 Run notes"),
    )
}
_HEADING_TAIL = re.compile(r"\s*(?:\(.*\)|[—–-]\s.*)$")
_CARRY_BANNER = "**Mechanical carry-forward**"  # what `materialize` opens the day's file with
_SNIPPET = 80


@dataclass(frozen=True)
class Context:
    """What one precommit run checks: a vault, a day and the pre-fetched context."""

    data_dir: Path | None
    day: str
    context: Path | None


Runner = Callable[[Context], tuple[int, str]]


@dataclass(frozen=True)
class CheckSpec:
    """One check, in the order precommit runs them."""

    name: str
    rule: str  # the action-items phase section it enforces
    note: str  # the 🪵 Run notes line prefix when it cannot run
    runner: Runner
    command: str = ""  # the stand-alone `scoutctl action-items` command, "" for one only precommit runs
    requires: str | None = None  # a connector that must be enabled
    weekend: bool = True  # runs on a weekend-briefing too
    warn_only: bool = False  # exit 1 is a warning (to note), not a failure (to fix)


@dataclass(frozen=True)
class CheckResult:
    spec: CheckSpec
    status: str
    exit_code: int | None
    output: str
    note: str | None = None

    @property
    def summary(self) -> str:
        first = self.output.splitlines()[0] if self.output else ""
        for prefix in (f"{self.spec.command}: ", f"{self.spec.name}: "):
            if first.startswith(prefix):
                return first[len(prefix) :]
        return first

    @property
    def details(self) -> list[str]:
        return self.output.splitlines()[1:]

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.spec.name,
            "command": self.spec.command or None,
            "rule": self.spec.rule,
            "status": self.status,
            "exit_code": self.exit_code,
            "summary": self.summary,
            "output": self.output,
            "note": self.note,
        }


@dataclass(frozen=True)
class PrecommitReport:
    day: str
    mode: str | None
    results: tuple[CheckResult, ...] = field(default_factory=tuple)

    def count(self, status: str) -> int:
        return sum(r.status == status for r in self.results)

    @property
    def notes(self) -> list[str]:
        return [r.note for r in self.results if r.note]

    @property
    def exit_code(self) -> int:
        if self.count(FAIL):
            return 1
        if self.count(WARN) or self.count(ERROR):
            return 2
        return 0

    @property
    def needs_pre_session(self) -> bool:
        """A check could not run because the pre-fetched context is missing or from another day."""
        return any(r.status == ERROR and "pre-session data" in r.output for r in self.results)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "date": self.day,
            "mode": self.mode,
            "exit_code": self.exit_code,
            "passed": self.exit_code == 0,
            "counts": {s: self.count(s) for s in (PASS, FAIL, WARN, ERROR, SKIPPED)},
            "checks": [r.to_json() for r in self.results],
            "notes": self.notes,
        }


# ----- the two checks only precommit runs ------------------------------------


def _snippet(line: str) -> str:
    text = line.strip()
    return text if len(text) <= _SNIPPET else text[: _SNIPPET - 1] + "…"


def _tag_of(line: str) -> str | None:
    """The task's own `[#TAG]`, read as the parser reads it: right after the checkbox (and a status emoji the
    parser strips). A tag later in the line (``after [#PLANREV] lands``, ``🔴 [#TAG]``) is not this task's id."""
    from scout.action_items.parser import STATUS_EMOJI
    from scout.ids import leading_prefix_pattern

    box = _TASK_LINE.match(line)
    rest = STATUS_EMOJI.sub("", line[box.end() :] if box else line).strip()
    match = leading_prefix_pattern().match(rest)
    return match.group(1) if match else None


def tag_problems(lines: Sequence[str]) -> list[str]:
    """*Every Task Line Has a Stable `[#TAG]`*: task lines with no tag, and tags on two open tasks."""
    problems: list[str] = []
    open_tags: Counter[str] = Counter()
    for number, line in enumerate(lines, start=1):
        if not _TASK_LINE.match(line):
            continue
        tag = _tag_of(line)
        if tag is None:
            problems.append(f"line {number} has no [#TAG]: {_snippet(line)}")
        elif _OPEN_LINE.match(line):
            open_tags[tag] += 1
    problems.extend(
        f"[#{tag}] is on {n} open tasks: each task has its own tag" for tag, n in sorted(open_tags.items()) if n > 1
    )
    return problems


def checked_row_problems(lines: Sequence[str]) -> list[str]:
    """Checked `- [x]` rows outside a ✅ section, unless marked ``_(kept intentionally — <reason>)_``."""
    problems: list[str] = []
    heading = ""
    for number, line in enumerate(lines, start=1):
        if match := _H2.match(line):
            heading = match.group(1).strip()
            continue
        if _DONE_LINE.match(line) and not heading.startswith("✅") and _KEPT not in line:
            where = f"## {heading}" if heading else "the top of the file"
            problems.append(f"line {number} is checked but sits under {where}: {_snippet(line)}")
    return problems


def layout_problems(lines: Sequence[str]) -> list[str]:
    """*Action Items File Format*: the fixed sections with their emoji, in order, each once, 🪵 Run notes last
    with at most :data:`RUN_NOTES_KEEP` runs, and no carry-forward banner left at the top. Sections the order
    doesn't name (🐾 Personal, 📥 Inbox, …) are free."""
    problems: list[str] = [
        f"line {n}: the mechanical carry-forward banner is still there"
        for n, line in enumerate(lines, start=1)
        if line.startswith(_CARRY_BANNER)
    ]
    headings = [(n, m.group(1).strip()) for n, line in enumerate(lines, start=1) if (m := _H2.match(line))]
    seen: dict[int, int] = {}
    last_rank, last_name = -1, ""
    for number, heading in headings:
        rank = next((i for i, (mark, _) in enumerate(SECTION_ORDER) if heading.startswith(mark)), None)
        if rank is None:
            if proper := _BARE_SECTION.get(_HEADING_TAIL.sub("", heading).replace("’", "'").lower()):
                problems.append(f"line {number}: ## {heading} has no emoji: write ## {proper}")
            continue
        name = SECTION_ORDER[rank][1]
        if rank in seen:
            problems.append(f"line {number}: a second ## {name} section (the first is on line {seen[rank]})")
            continue
        seen[rank] = number
        if rank < last_rank:
            problems.append(f"line {number}: ## {name} comes after ## {last_name}")
        else:
            last_rank, last_name = rank, name
    notes = seen.get(len(SECTION_ORDER) - 1)
    if notes is None:
        problems.append("no ## 🪵 Run notes & connector availability section")
        return problems
    after = [(n, h) for n, h in headings if n > notes]
    if after:
        problems.append(f"## 🪵 Run notes is not the last section: ## {after[0][1]} follows it")
    end = after[0][0] - 1 if after else len(lines)
    runs = sum(bool(_RUN_ENTRY.match(line)) for line in lines[notes:end])
    if runs > RUN_NOTES_KEEP:
        problems.append(f"## 🪵 Run notes holds {runs} runs; keep the newest {RUN_NOTES_KEEP}")
    return problems


def parent_problems(*files: Sequence[str]) -> list[str]:
    """*Board Fields*: an open parent has two or more open children (across the daily file and the
    backlog), and never an ``Action:``. A task is a parent when another task names it in ``- Parent:``."""
    open_tags: set[str] = set()
    with_action: set[str] = set()
    named: set[str] = set()
    open_children: Counter[str] = Counter()
    for lines in files:
        tag, is_open = None, False
        for line in lines:
            if _TASK_LINE.match(line) and not line[0].isspace():
                tag, is_open = _tag_of(line), bool(_OPEN_LINE.match(line))
                if tag and is_open:
                    open_tags.add(tag)
            elif line and not line[0].isspace():
                tag = None
            elif tag and (match := _PARENT.match(line)):
                named.add(match.group(1))
                open_children[match.group(1)] += is_open
            elif tag and is_open and _ACTION.match(line):
                with_action.add(tag)
    problems = []
    for parent in sorted(named & open_tags):
        n = open_children[parent]
        if n < 2:
            problems.append(f"[#{parent}] is an open parent with {n} open child task{'s' if n != 1 else ''}")
        if parent in with_action:
            problems.append(f"[#{parent}] is a parent and carries `Action:`")
    return problems


def dismissed_problems(lines: Sequence[str], dismissed: set[str]) -> list[str]:
    """*Inbox and Loose ends*: entries the user closed (``dismissed.md``) that are back."""
    from scout.action_items.side_entries import dismissed_entries

    return [
        f"line {span.start + 1} was dismissed by the user: {_snippet(lines[span.start])}"
        for span in dismissed_entries(list(lines), dismissed)
    ]


def _daily(ctx: Context) -> list[str]:
    """Today's daily file with fenced lines blanked, so a finding's line number is the file's."""
    from scout import paths
    from scout.action_items.prefetched import PrefetchCheckError

    daily = paths.action_items_daily_path(ctx.data_dir, date=_dt.date.fromisoformat(ctx.day))
    if not daily.is_file():
        raise PrefetchCheckError(f"no action-items file for {ctx.day} ({daily}); write it first")
    text = daily.read_text(encoding="utf-8")
    out: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            out.append("")
        else:
            out.append("" if fenced else line)
    return out


def _run_tags(ctx: Context) -> tuple[int, str]:
    lines = _daily(ctx)
    problems = tag_problems(lines)
    if not problems:
        n = sum(bool(_TASK_LINE.match(line)) for line in lines)
        return 0, f"tags: all {n} task line{'s' if n != 1 else ''} carry a [#TAG], none open twice\n"
    body = "".join(f"  {p}\n" for p in problems)
    return 1, (
        f"tags: {len(problems)} problem{'s' if len(problems) != 1 else ''} with task tags:\n{body}"
        "Give each untagged line a tag (`scripts/scoutctl action-items backfill-prefixes <daily file>` tags them "
        "all; a carried task keeps the tag it had). A line whose tag sits later in it, as after a priority emoji, "
        "gets it moved to right after the checkbox. For a tag on two open tasks: the same task twice becomes one "
        "row; two different tasks keep the older one's tag and the other gets a new one from "
        "`scripts/scoutctl action-items new-prefix` (rename its context note too). Then run this again.\n"
    )


def _run_checked_rows(ctx: Context) -> tuple[int, str]:
    problems = checked_row_problems(_daily(ctx))
    if not problems:
        return 0, "checked-rows: every checked row is in ✅ Recently Completed\n"
    body = "".join(f"  {p}\n" for p in problems)
    return 1, (
        f"checked-rows: {len(problems)} checked row{'s' if len(problems) != 1 else ''} outside "
        f"✅ Recently Completed:\n{body}"
        "Write each closure's ✅ Recently Completed entry (date and evidence) and delete the origin row, or, if "
        "it must stay where it is, end it with `_(kept intentionally — <reason>)_`. Then run this again.\n"
    )


def _run_layout(ctx: Context) -> tuple[int, str]:
    problems = layout_problems(_daily(ctx))
    if not problems:
        return 0, "layout: sections in order, 🪵 Run notes last\n"
    body = "".join(f"  {p}\n" for p in problems)
    order = " · ".join(name for _, name in SECTION_ORDER)
    return 1, (
        f"layout: {len(problems)} problem{'s' if len(problems) != 1 else ''} with the file's sections:\n{body}"
        f"The order is {order} (other sections may sit between them). Merge a section that appears twice, move "
        f"🪵 Run notes to the bottom with this run's entry first, and keep its newest {RUN_NOTES_KEEP} runs. "
        "Remove the banner once the list is updated for today; if it names auto-archived items, put that count in "
        "🪵 Run notes first. Then run this again.\n"
    )


def _run_parents(ctx: Context) -> tuple[int, str]:
    from scout import paths

    backlog = paths.action_items_dir(ctx.data_dir) / "backlog.md"
    files = [_daily(ctx)]
    if backlog.is_file():
        files.append(backlog.read_text(encoding="utf-8").splitlines())
    problems = parent_problems(*files)
    if not problems:
        return 0, "parents: every open parent has two or more open children\n"
    body = "".join(f"  {p}\n" for p in problems)
    return 1, (
        f"parents: {len(problems)} problem{'s' if len(problems) != 1 else ''} with parent tasks:\n{body}"
        "With one open child left, promote it (drop its `Parent:`) and close the parent; with none, close the "
        "parent. Closing ticks it into ✅ Recently Completed with its children as the evidence. A parent never "
        "carries `Action:`. Then run this again.\n"
    )


def _context_or_none(ctx: Context) -> dict[str, Any] | None:
    """Today's pre-fetched context, or None: missing, unreadable or from another day."""
    from scout.action_items.prefetched import PrefetchCheckError, context_path, load_context

    try:
        return load_context(context_path(ctx.data_dir, ctx.context), today=ctx.day)
    except PrefetchCheckError:
        return None


def _run_closures(ctx: Context) -> tuple[int, str]:
    from scout import paths
    from scout.action_items.carried import closure_problems
    from scout.action_items.continuity import live_lines, open_before

    _daily(ctx)  # raises when there is no file yet
    day = _dt.date.fromisoformat(ctx.day)
    daily = paths.action_items_daily_path(ctx.data_dir, date=day)
    _, before = open_before(paths.data_dir(ctx.data_dir), day)
    changes = (_context_or_none(ctx) or {}).get("delegate_changes")
    problems = closure_problems(
        live_lines(daily.read_text(encoding="utf-8")),
        before=before,
        delegate_changes=[row for row in changes if isinstance(row, dict)] if isinstance(changes, list) else [],
    )
    if not problems:
        return 0, "closures: every task closed today has its evidence\n"
    body = "".join(f"  {p}\n" for p in problems)
    return 1, (
        f"closures: {len(problems)} problem{'s' if len(problems) != 1 else ''} with tasks closed today:\n{body}"
        "Add `  - Evidence: <what shows it is done>` under the entry: a link, a commit, a message's time, or the "
        "user's own words or check mark. If nothing shows it is done, it isn't: uncheck it and put it back in its "
        "section. For one an agent checked, add `  - Completed by: delegate-<id>`. Then run this again.\n"
    )


def _run_carried_lines(ctx: Context) -> tuple[int, str]:
    from scout import paths
    from scout.action_items.carried import CARRY_CHANGE_FORMAT, carried_line_problems
    from scout.action_items.continuity import live_lines
    from scout.action_items.topics import topic_tags

    lines = _daily(ctx)
    context = _context_or_none(ctx)
    before = context.get("task_lines_before") if context else None
    if not isinstance(before, dict):
        return 0, "carried-lines: no record of the tasks from before this run, so nothing to compare\n"
    backlog = paths.action_items_dir(ctx.data_dir) / "backlog.md"
    problems = carried_line_problems(
        lines,
        live_lines(backlog.read_text(encoding="utf-8")) if backlog.is_file() else [],
        before=before,
        topics=topic_tags(ctx.data_dir),
    )
    if not problems:
        return 0, "carried-lines: every plan marker, topic and parent kept\n"
    body = "".join(f"  {p}\n" for p in problems)
    return 1, (
        f"carried-lines: {len(problems)} machine line{'s' if len(problems) != 1 else ''} lost or changed:\n{body}"
        "Put each line back under its task exactly as shown, plan markers first (estimate, block, actual). If the "
        f"change is right, say why in this run's 🪵 Run notes entry: `{CARRY_CHANGE_FORMAT}`. Then run this again.\n"
    )


def _run_dismissed(ctx: Context) -> tuple[int, str]:
    from scout.action_items.dismissed import dismissed_keys

    problems = dismissed_problems(_daily(ctx), set(dismissed_keys(ctx.data_dir)))
    if not problems:
        return 0, "dismissed: no dismissed entry is back in Inbox or Loose ends\n"
    body = "".join(f"  {p}\n" for p in problems)
    return 1, (
        f"dismissed: {len(problems)} dismissed {'entries are' if len(problems) != 1 else 'entry is'} back:\n{body}"
        "Delete each one. If there is something new behind the same link, make it a task instead. "
        "Then run this again.\n"
    )


# ----- the check-* commands, called in-process -------------------------------


def _cli(func: str, *, context: bool = True, **fixed: Any) -> Runner:
    """A runner that calls ``scout.action_items.cli.<func>`` and returns its exit code and stdout."""

    def run(ctx: Context) -> tuple[int, str]:
        import typer

        from scout.action_items import cli

        kwargs: dict[str, Any] = {"date": ctx.day, "data_dir": ctx.data_dir, "json_out": False, **fixed}
        if context:
            kwargs["context"] = ctx.context
        buffer = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(buffer):
            try:
                getattr(cli, func)(**kwargs)
            except typer.Exit as e:
                code = e.exit_code
        return code, buffer.getvalue()

    return run


CHECKS: tuple[CheckSpec, ...] = (
    # 1. Structure first: every later check keys tasks by their [#TAG].
    CheckSpec("tags", "Every Task Line Has a Stable [#TAG]", "tag check could not run", _run_tags),
    CheckSpec(
        "checked-rows", "Leave-State Compose Gate (close-outs)", "checked-row check could not run", _run_checked_rows
    ),
    CheckSpec("layout", "Action Items File Format", "layout check could not run", _run_layout),
    CheckSpec("parents", "Board Fields: Parent", "parent check could not run", _run_parents),
    # 2. Which tasks exist: nothing open yesterday may vanish, no pre-fetched review request may be missing.
    CheckSpec(
        "continuity",
        "Continuity-Dropoff Audit",
        "continuity check could not run",
        _cli("cli_check_continuity", context=False),
        command="check-continuity",
    ),
    CheckSpec("closures", "Leave-State Compose Gate (close-outs)", "closure check could not run", _run_closures),
    CheckSpec("carried-lines", "Plan Markers Carry Verbatim", "carried-line check could not run", _run_carried_lines),
    CheckSpec("dismissed", "Inbox and Loose ends", "dismissed-entry check could not run", _run_dismissed),
    CheckSpec(
        "review-requests",
        "Review Requests Never Drop",
        "review-request check could not run",
        _cli("cli_check_review_requests"),
        command="check-review-requests",
    ),
    # 3. Where each task sits, then how it reads.
    CheckSpec(
        "tier-ceiling",
        "Deadline-Distance Ceiling",
        "tier ceiling check could not run",
        _cli("cli_check_tier_ceiling"),
        command="check-tier-ceiling",
    ),
    CheckSpec(
        "demotion",
        "Past-Due Tasks Step Down",
        "demotion check could not run",
        _cli("cli_check_demotion"),
        command="check-demotion",
    ),
    CheckSpec(
        "titles",
        "Clean Title, Prose Body, Refs Block",
        "title check could not run",
        _cli("cli_check_titles", context=False, list_all=False),
        command="check-titles",
    ),
    # 4. What this run's digest and run notes report, for the connectors the vault has.
    CheckSpec(
        "linear-delta",
        "Linear: own activity since the last run",
        "linear-delta check could not run",
        _cli("cli_check_linear_delta"),
        command="check-linear-delta",
        requires="linear",
        weekend=False,
    ),
    CheckSpec(
        "red-polls",
        "Slack: 🔴 project channel poll",
        "red-poll check could not run",
        _cli("cli_check_red_polls"),
        command="check-red-polls",
        requires="slack",
        weekend=False,
    ),
    # 5. Last, the file's size: fixing the others changes it, and `fit` may move tasks to the backlog.
    CheckSpec(
        "size",
        "The Backlog and the Budget",
        "size check could not run",
        _cli("cli_check_size", context=False),
        command="check-size",
        warn_only=True,
    ),
)


def enabled_connectors(data_dir: Path | None) -> set[str]:
    """``connectors.enabled`` from the vault's scout-config.yaml, legacy keys mapped to their names."""
    from scout.config import user_value
    from scout.scripts.connector_probes import normalize_connector_keys

    block = user_value("connectors", data_dir)
    enabled = block.get("enabled") if isinstance(block, dict) else None
    if not isinstance(enabled, list):
        return set()
    return normalize_connector_keys({str(k) for k in enabled if isinstance(k, str)})


def _skip_reason(spec: CheckSpec, mode: str | None, connectors: set[str]) -> str | None:
    if not spec.weekend and mode == WEEKEND_MODE:
        return f"not run on a {WEEKEND_MODE}"
    if spec.requires and spec.requires not in connectors:
        return f"{spec.requires.capitalize()} is not connected"
    return None


def _note(spec: CheckSpec, status: str, output: str) -> str | None:
    if status == ERROR:
        message = next((m.group(1) for line in output.splitlines() if (m := _CANNOT.search(line))), None)
        return f"{spec.note}: {message or (output.strip().splitlines() or ['no output'])[0]}"
    if status == WARN:
        numbers = [line.strip() for line in output.splitlines()[1:] if line.startswith("  ")]
        return "action items over budget: " + ("; ".join(numbers) or "see `check-size`")
    return None


def _run_one(spec: CheckSpec, ctx: Context) -> CheckResult:
    from scout.action_items.prefetched import PrefetchCheckError

    try:
        code, output = spec.runner(ctx)
    except PrefetchCheckError as e:
        code, output = 2, f"{spec.name}: cannot check — {e}\n"
    except Exception as e:  # a bug in one check must not hide the others' findings
        code, output = 2, f"{spec.name}: cannot check — {type(e).__name__}: {e}\n"
    if code == 0:
        status = PASS
    elif code == 1:
        status = WARN if spec.warn_only else FAIL
    else:
        status = ERROR
    return CheckResult(spec, status, code, output, _note(spec, status, output))


def run_precommit(
    *,
    data_dir: Path | None,
    day: str,
    context: Path | None = None,
    mode: str | None = None,
    connectors: set[str] | None = None,
    checks: Sequence[CheckSpec] = CHECKS,
) -> PrecommitReport:
    """Run every check on ``day``'s action items, in order. ``connectors`` defaults to the vault's own."""
    _dt.date.fromisoformat(day)
    enabled = enabled_connectors(data_dir) if connectors is None else connectors
    ctx = Context(data_dir=data_dir, day=day, context=context)
    results = []
    for spec in checks:
        reason = _skip_reason(spec, mode, enabled)
        if reason is not None:
            results.append(CheckResult(spec, SKIPPED, None, f"{spec.name}: {reason}\n"))
        else:
            results.append(_run_one(spec, ctx))
    return PrecommitReport(day=day, mode=mode, results=tuple(results))


def render(report: PrecommitReport) -> str:
    """The human-readable list: one line per check, a failing check's findings under it, then what to do."""
    fixes, notes = report.count(FAIL), len(report.notes)
    if report.exit_code == 0:
        verdict = "all clear"
    else:
        parts = [f"{fixes} to fix"] if fixes else []
        parts += [f"{notes} to note in 🪵 Run notes"] if notes else []
        verdict = ", ".join(parts)
    out = [f"precommit: {len(report.results)} checks on {report.day}: {verdict}"]
    for r in report.results:
        out.append(f"  {_MARK[r.status]:<13} {r.spec.name}: {r.summary}")
        out.extend(f"      {line}" for line in r.details)
    if fixes:
        out.append("Fix each FAIL as its lines say, then run `scripts/scoutctl action-items precommit` again.")
    if report.needs_pre_session:
        out.append(
            "A check needs today's pre-fetched context: run `scripts/scoutctl pre-session data <run mode>` once, "
            "then run this again."
        )
    if notes:
        out.append(
            "Add these lines to this run's 🪵 Run notes entry" + (" once the FAILs are fixed:" if fixes else ":")
        )
        out.extend(f"  - {n}" for n in report.notes)
    return "\n".join(out) + "\n"
