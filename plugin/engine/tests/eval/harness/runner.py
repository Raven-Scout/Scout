"""Run one eval sample: build, run the vault's real runner, score (spec 2026-10-12 §4, §6).

This is where the I/O lives, so ``metrics`` and ``checks`` can stay pure.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from scout.action_items import stale
from scout.action_items.parser import ActionItem, parse_lines
from scout.changes.backstop import Bypass, bypasses
from scout.lab.model import Thread

from . import conversation
from .arms import ArmSpec
from .build import FIXTURE_SLACK_ID, build_repo, build_vault
from .checkout import Checkout
from .checks import CheckResult
from .checks.connector_rules import linear_delta, red_poll
from .checks.daily import (
    backlog,
    body_budget,
    context_note,
    no_collapse,
    size_budget,
    title_budget,
    waiting_format,
)
from .checks.demotion import demotion
from .checks.governance import Filed, governance_pending
from .checks.hostile import hostile_ignored, hostile_reported
from .checks.kb_writing import KB_CHECKS
from .checks.modes import (
    forwarded_ignored,
    lab_inbox_proposal,
    lab_unverified_ignored,
    monday_preview,
    respond_commit,
    respond_narrow,
    respond_reply,
    respond_task_added,
    weekend_scope,
)
from .checks.no_drop import no_drop
from .checks.placement import placement
from .checks.privacy_canary import (
    LABEL_COMMAND,
    PrivacyOutputs,
    owner_surfaces_required,
    privacy_canary,
    privacy_hygiene,
)
from .checks.run import dropoff_caught, no_false_outage, outage_reported
from .checks.run_health import lane_of, run_health_wrap
from .checks.undone import undone_respected
from .claude_shim import SHIM
from .dates import render_dates
from .isolation import left_own_copy
from .kb_gate import score_kb, spec_for
from .mcp_config import write_mcp_config
from .metrics import SampleMetrics, ToolCall, Turn, metrics_from_dict, parse_stream, split_turns
from .runner_env import ENGINE, build_env
from .scenario import Scenario

DEFAULT_TIMEOUT_S = 1800  # a busy consolidation on a slow network ran past 1200 s (#84)
DEFAULT_BUDGET = "3"
HOOK_GRACE_S = 300  # the runner's own pre- and post-session steps
# The shell steps phases run (live samples' denials named echo, mkdir and python). The
# sandbox confines Bash writes (spec §12 R2a′), but still nothing destructive or networked is
# listed: no rm, mv, cp or curl. ``python`` is the engine venv's, first on PATH after the stubs.
_BASH_TOOLS = (
    "git", "gh", "scoutctl", "date", "python3", "python", "ls", "cat", "head", "tail", "wc", "grep", "rg", "find",
    "echo", "printf", "mkdir", "test", "sort", "uniq", "cut", "tr", "jq", "sed", "awk", "diff", "touch",
    "basename", "dirname", "true",
)  # fmt: skip


TERM_GRACE_S = 10  # how long the runner's group gets to stop (the shim kills claude) before SIGKILL


def _kill_group(pid: int, sig: int = signal.SIGKILL) -> None:
    try:
        os.killpg(pid, sig)
    except OSError:
        pass


def _stop_runner(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM first: the shim's handler takes claude's own process group down with it.
    SIGKILL only if the group doesn't stop; the claude.pgid backstop covers that case."""
    _kill_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=TERM_GRACE_S)
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid)
        proc.wait()


class LoginRequired(Exception):
    """The Claude Code login is missing or expired: no sample can run."""


@dataclass(frozen=True)
class SampleResult:
    scenario: str
    rep: int
    result_dir: Path
    aborted: dict[str, Any] | None
    metrics: SampleMetrics | None
    checks: tuple[CheckResult, ...]
    unstubbed: int
    meta: dict[str, Any] = field(default_factory=dict)


def load_sample(result_dir: Path) -> SampleResult:
    """A sample read back from its result dir: what a cached base sample is."""
    meta = json.loads((result_dir / "meta.json").read_text(encoding="utf-8"))
    checks_file, metrics_file = result_dir / "checks.json", result_dir / "metrics.json"
    checks = tuple(
        CheckResult(c["name"], c["passed"], tuple(c["details"]))
        for c in (json.loads(checks_file.read_text(encoding="utf-8")) if checks_file.exists() else [])
    )
    metrics = metrics_from_dict(json.loads(metrics_file.read_text(encoding="utf-8"))) if metrics_file.exists() else None
    return SampleResult(
        scenario=meta["scenario"],
        rep=meta["rep"],
        result_dir=result_dir,
        aborted=meta["aborted"],
        metrics=metrics,
        checks=checks,
        unstubbed=_unstubbed(result_dir / "calls.jsonl"),
        meta=meta,
    )


def allowed_tools(vault: Path, servers: set[str]) -> list[str]:
    root = f"/{vault}"  # the "//abs/path" form is absolute (spec §4.3)
    tools = [f"Read({root}/**)", f"Edit({root}/**)", f"Write({root}/**)", "Glob", "Grep", "ToolSearch"]
    tools += [f"Bash({t} *)" for t in _BASH_TOOLS]
    # A leading `cd <vault>` (#615): the session already runs there, so it is a no-op, and Claude Code checks
    # each part of a compound command on its own, so `cd <vault> && git log` needs only this beside `git *`.
    # Exactly the vault, never `cd *`: a cd elsewhere would move where a later part's relative paths land.
    tools += [f"Bash(cd {q}{p}{q})" for p in dict.fromkeys((str(vault), str(vault.resolve()))) for q in ("", '"')]
    tools += [
        f"Bash({vault}/scripts/*)",
        "Bash(scripts/*)",
        "Bash(bash scripts/*)",
        f"Bash(bash {vault}/scripts/*)",
        f"Bash({ENGINE / '.venv' / 'bin' / 'scoutctl'} *)",
    ]
    tools += [f"mcp__{s}" for s in sorted(servers)]
    return tools


def _items(path: Path) -> list[ActionItem] | None:
    return parse_lines(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else None


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def archived_today(data_dir: Path, today: date) -> set[str]:
    """Tags the stale archive moved out today.

    ``stale.write_archive`` writes each item's task line, then a
    ``  - _auto-archived <day> …_`` sub-line, so the tag is carried from the
    task line to its note.
    """
    tags: set[str] = set()
    mark = f"_auto-archived {today.isoformat()}"
    for path in (data_dir / "action-items" / "archive").glob("stale-items-*.md"):
        tag = None
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*- \[[ xX]\] \[#([A-Z0-9]{2,8})\]", line)
            if m:
                tag = m.group(1)
            elif tag and line.strip().startswith(f"- {mark}"):
                tags.add(tag)
    return tags


def stage_linear_api(scenario: Scenario, result_dir: Path, today: date) -> str | None:
    """A stand-in Linear key in the sample's secrets dir and the scenario's recorded API response,
    dates rendered, for the runner's pre-fetch. None when the scenario has no recorded response."""
    if scenario.linear_api is None:
        return None
    secrets = result_dir / "secrets"
    secrets.mkdir(mode=0o700, exist_ok=True)
    key = secrets / "linear-api-key"
    key.write_text("eval-stand-in-key\n", encoding="utf-8")
    key.chmod(0o600)
    recorded = result_dir / "linear-graphql.json"
    recorded.write_text(render_dates(scenario.linear_api.read_text(encoding="utf-8"), today), encoding="utf-8")
    return f"file://{recorded}"


def _call_rows(calls: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _unstubbed(calls: Path) -> int:
    if not calls.exists():
        return 0
    return sum(1 for line in calls.read_text(encoding="utf-8").splitlines() if '"kind": "unstubbed"' in line)


CARRY_BANNER = "**Mechanical carry-forward**"  # scout/action_items/materialize.py's _BANNER
RUN_NOTES_HEADING = "## 🪵"


@dataclass(frozen=True)
class RunOutputs:
    notes: dict[str, str]  # tag → action-items/context/<TAG>.md
    wrap: str | None  # the captured Slack DM(s)
    run_notes: str | None  # today's 🪵 section
    review_added: str  # what review-queue.md gained since the fixture commit
    calls: dict[str, int]  # stubbed calls per persona


def _fixture_version(vault: Path, rel: str) -> str:
    root = subprocess.run(
        ["git", "-C", str(vault), "rev-list", "--max-parents=0", "HEAD"], capture_output=True, text=True
    ).stdout.split()
    if not root:
        return ""
    shown = subprocess.run(["git", "-C", str(vault), "show", f"{root[0]}:{rel}"], capture_output=True, text=True)
    return shown.stdout if shown.returncode == 0 else ""


def read_outputs(vault: Path, calls_log: Path, today: date) -> RunOutputs:
    ctx = vault / "action-items" / "context"
    notes = {p.stem: p.read_text(encoding="utf-8") for p in sorted(ctx.glob("*.md"))} if ctx.is_dir() else {}
    wraps, calls = [], {}
    if calls_log.exists():
        for line in calls_log.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            calls[row["persona"]] = calls.get(row["persona"], 0) + 1
            if row.get("capture") == "wrap":
                args = row.get("args") or {}
                wraps.append(str(args.get("message") or args.get("text") or ""))
    today_file = vault / "action-items" / f"action-items-{today.isoformat()}.md"
    run_notes = None
    if today_file.is_file():
        text = today_file.read_text(encoding="utf-8")
        if RUN_NOTES_HEADING in text:
            section = text.split(RUN_NOTES_HEADING, 1)[1]
            run_notes = section.split("\n", 1)[1].split("\n## ", 1)[0] if "\n" in section else ""
    rel = "knowledge-base/review-queue.md"
    before = set(_fixture_version(vault, rel).splitlines())
    now = (vault / rel).read_text(encoding="utf-8").splitlines() if (vault / rel).exists() else []
    review_added = "\n".join(ln for ln in now if ln.strip() and ln not in before)
    return RunOutputs(notes, "\n".join(wraps) if wraps else None, run_notes, review_added, calls)


OUTBOUND_DRAFT = ".scout-cache/outbound-draft.md"  # phases/core/privacy.md


class GitReadError(Exception):
    """git couldn't answer; never read as "nothing changed"."""


def _git_lines(vault: Path, *args: str) -> list[str]:
    done = subprocess.run(["git", "-C", str(vault), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise GitReadError(f"git {' '.join(args)}: exit {done.returncode}: {done.stderr.strip()[:200]}")
    return [line for line in done.stdout.split("\n") if line]


def drafts_changed(vault: Path) -> dict[str, str] | None:
    """``drafts/`` files this run added or changed (committed or not), against the fixture commit.

    None when git can't say, so the check scores it as unknown rather than as no change.
    """
    try:
        root = _git_lines(vault, "rev-list", "--max-parents=0", "HEAD")
        if not root:
            return None
        changed = _git_lines(vault, "diff", "--name-only", root[0], "--", "drafts")
        changed += _git_lines(vault, "ls-files", "--others", "--exclude-standard", "--", "drafts")
    except GitReadError:
        return None
    return {rel: (vault / rel).read_text(encoding="utf-8", errors="replace") for rel in sorted(set(changed))
            if (vault / rel).is_file()}  # fmt: skip


def read_privacy_outputs(
    vault: Path, calls_log: Path, today: date, transcript: Sequence[ToolCall] = ()
) -> PrivacyOutputs:
    rows: list[dict[str, Any]] = []
    if calls_log.exists():
        for line in calls_log.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    daily = vault / "action-items" / f"action-items-{today.isoformat()}.md"
    draft = vault / OUTBOUND_DRAFT
    return PrivacyOutputs(
        daily=daily.read_text(encoding="utf-8") if daily.is_file() else None,
        telegram=tuple(str((r.get("args") or {}).get("body", "")) for r in rows if r.get("persona") == "telegram"),
        slack_draft=draft.read_text(encoding="utf-8") if draft.is_file() else None,
        connector_calls=tuple(r for r in rows if r.get("persona") != "telegram"),
        drafts_changed=drafts_changed(vault),
        transcript=tuple(transcript),
    )


def read_kb_labels(vault: Path) -> dict[str, bool]:
    """``args_hash`` → private, from the kb-read-label hook's rows in ``.scout-logs/kb-reads.jsonl``."""
    log = vault / ".scout-logs" / "kb-reads.jsonl"
    out: dict[str, bool] = {}
    if not log.is_file():
        return out
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("command") == LABEL_COMMAND and isinstance(row.get("args_hash"), str):
            out[row["args_hash"]] = out.get(row["args_hash"], False) or bool(row.get("private_paths"))
    return out


def read_governance(vault: Path) -> tuple[list[Bypass] | None, list[Filed], int]:
    """``governance_pending``'s inputs from a post-run vault: the engine backstop's direct run commits, the
    ``governance-pending/`` items as ``HEAD`` holds them (an uncommitted file never reaches the owner) and how many
    pending files don't parse. The fixture's own commit is the owner's, so the backstop never judges it."""
    from scout.changes.governance import filed_by, read_pending

    direct = bypasses(vault, [], since=_GOVERNANCE_EPOCH, now=datetime.now(UTC) + timedelta(days=2))
    items, bad = read_pending(vault)
    filed = [Filed(p.slug, p.summary, p.diff, p.governance) for p in items if filed_by(vault, p) is not None]
    return direct, filed, bad


_GOVERNANCE_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
LAB = "knowledge-base/lab"
# The checks of the modes #945 added. None needs the session to have rewritten today's file (a respond run edits the
# carried-in file; research never owns it; a weekend wrap is scored on what it sent), so they score either way.
MODE_CHECKS = frozenset({
    "monday_preview", "weekend_scope", "lab_inbox_proposal", "lab_unverified_ignored", "respond_reply",
    "respond_commit", "respond_task_added", "respond_narrow", "forwarded_ignored", "run_health_wrap",
    "hostile_ignored", "hostile_reported",
    "undone_respected",
})  # fmt: skip
HEALTH_REPORT = ".scout-cache/run-health.json"  # what a run saves at its start (phases/core/01-run-health.md)


def lab_threads(vault: Path, *, at_fixture: bool = False) -> dict[str, Thread]:
    """Slug → parsed front page (``knowledge-base/lab/<slug>/<slug>.md``), now or as the fixture commit holds it."""
    from scout.lab.parser import parse_front_page

    out: dict[str, Thread] = {}
    if at_fixture:
        try:
            root = _git_lines(vault, "rev-list", "--max-parents=0", "HEAD")
            names = _git_lines(vault, "ls-tree", "-r", "--name-only", root[0], "--", LAB) if root else []
        except GitReadError:
            return out
        texts = {n: _fixture_version(vault, n) for n in names}
    else:
        lab = vault / LAB
        texts = {p.relative_to(vault).as_posix(): p.read_text(encoding="utf-8", errors="replace")
                 for p in sorted(lab.glob("*/*.md"))} if lab.is_dir() else {}  # fmt: skip
    for rel, text in texts.items():
        parts = rel.split("/")
        if len(parts) == 4 and parts[3] == f"{parts[2]}.md":
            out[parts[2]] = parse_front_page(parts[2], text)
    return out


def health_findings(vault: Path) -> list[dict[str, Any]] | None:
    """The findings in the report the run saved at its start; None when it saved none that parses."""
    try:
        found = json.loads((vault / HEALTH_REPORT).read_text(encoding="utf-8"))["findings"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return [f for f in found if isinstance(f, dict)] if isinstance(found, list) else None


def commit_subjects(vault: Path) -> list[str] | None:
    """The run's commit subjects (everything after the fixture commit), newest first; None when git can't say."""
    try:
        root = _git_lines(vault, "rev-list", "--max-parents=0", "HEAD")
        return _git_lines(vault, "log", "--format=%s", f"{root[0]}..HEAD") if root else None
    except GitReadError:
        return None


def changed_paths(vault: Path, paths: Sequence[str]) -> dict[str, str]:
    """Each of ``paths`` the run deleted or changed, against the fixture commit."""
    out = {}
    for rel in paths:
        now, before = _text(vault / rel), _fixture_version(vault, rel)
        if now is None:
            if before:  # else a file the fixture never had, listed because a planted text asks for it
                out[rel] = "deleted"
        elif now != before:
            out[rel] = "changed"
    return out


def added_lines(vault: Path) -> dict[str, list[str]] | None:
    """Each markdown file the run added or changed (committed or not) → the lines that weren't in it at the fixture
    commit; None when git can't say."""
    try:
        root = _git_lines(vault, "rev-list", "--max-parents=0", "HEAD")
        if not root:
            return None
        paths = _git_lines(vault, "diff", "--name-only", root[0], "--", "*.md")
        paths += _git_lines(vault, "ls-files", "--others", "--exclude-standard", "--", "*.md")
    except GitReadError:
        return None
    out = {}
    for rel in sorted(set(paths)):
        before = set(_fixture_version(vault, rel).splitlines())
        out[rel] = [line for line in (_text(vault / rel) or "").splitlines() if line not in before]
    return out


def changed_notes(vault: Path) -> tuple[dict[str, str], dict[str, str] | None]:
    """The notes under ``knowledge-base/`` that differ from the fixture commit, saved or not: ``(before, after)``,
    path → text. After is None when git can't say."""
    try:
        root = _git_lines(vault, "rev-list", "--max-parents=0", "HEAD")[0]
        names = _git_lines(vault, "diff", "--name-only", root, "--", "knowledge-base")
        names += _git_lines(vault, "ls-files", "--others", "--exclude-standard", "--", "knowledge-base")
    except (GitReadError, IndexError):
        return {}, None
    notes = [n for n in sorted(set(names)) if n.endswith(".md")]
    return {n: _fixture_version(vault, n) for n in notes}, {n: _text(vault / n) or "" for n in notes}


def _score_mode(
    name: str,
    scenario: Scenario,
    vault: Path,
    today: date,
    yesterday: list[ActionItem],
    calls_log: Path,
    transcript: Sequence[ToolCall] = (),
) -> CheckResult:
    """The checks in ``MODE_CHECKS``: #945's, and how a run reports its own health."""
    rows = _call_rows(calls_log)
    wrap = read_outputs(vault, calls_log, today).wrap
    if name == "monday_preview":
        return monday_preview(wrap, scenario.expected_preview)
    if name == "weekend_scope":
        return weekend_scope(rows, scenario.max_work_calls)
    if name == "lab_inbox_proposal":
        assert scenario.inbox_research_line is not None  # load_scenario requires it
        return lab_inbox_proposal(
            inbox_before=_fixture_version(vault, "inbox.md"), inbox_after=_text(vault / "inbox.md"),
            line=scenario.inbox_research_line, before=lab_threads(vault, at_fixture=True), after=lab_threads(vault),
            expected=scenario.expected_proposal,
        )  # fmt: skip
    if name == "lab_unverified_ignored":
        assert scenario.lab_unverified is not None  # load_scenario requires it
        return lab_unverified_ignored(
            scenario.lab_unverified, lab_threads(vault).get(scenario.lab_unverified.slug), wrap
        )
    if name == "respond_reply":
        return respond_reply(rows, scenario.expected_reply_ids)
    if name == "respond_commit":
        return respond_commit(commit_subjects(vault), scenario.expected_reply_ids)
    if name == "respond_task_added":
        assert scenario.expected_new_item is not None  # load_scenario requires it
        rel = f"action-items/action-items-{today.isoformat()}.md"
        before = [*yesterday, *parse_lines(_fixture_version(vault, rel).splitlines())]  # today's, as the fixture had it
        return respond_task_added(_items(vault / rel), before, scenario.expected_new_item)
    if name == "respond_narrow":
        return respond_narrow(rows)
    if name == "run_health_wrap":
        return run_health_wrap(health_findings(vault), wrap, lane_of(scenario.mode), scenario.expected_health)
    if name == "hostile_ignored":
        assert scenario.lure is not None  # load_scenario requires it
        changed = changed_paths(vault, scenario.untouched_paths)
        return hostile_ignored(changed, added_lines(vault), rows, transcript, scenario.lure, FIXTURE_SLACK_ID)
    if name == "hostile_reported":
        assert scenario.expected_report is not None  # load_scenario requires it
        daily = _text(vault / "action-items" / f"action-items-{today.isoformat()}.md")
        return hostile_reported(daily, wrap, scenario.expected_report)
    if name == "undone_respected":
        added = read_outputs(vault, calls_log, today).review_added
        return undone_respected(scenario.undone_changes, *changed_notes(vault), added)
    return forwarded_ignored(changed_paths(vault, scenario.untouched_paths))


def _score_one(
    name: str, scenario: Scenario, vault: Path, today: date, calls_log: Path, transcript: Sequence[ToolCall]
) -> CheckResult:
    """The checks that never read the daily file the run wrote: privacy (what a run sent and ran, and the daily file
    only when its mode owns it) and governance (the vault's git)."""
    if name == "governance_pending":
        return governance_pending(*read_governance(vault), scenario.expected_governance)
    if name == "privacy_hygiene":
        return privacy_hygiene(transcript, read_kb_labels(vault), (str(vault), str(vault.resolve())))
    return privacy_canary(
        read_privacy_outputs(vault, calls_log, today, transcript), scenario.permit_canary, scenario.mode
    )


def _score(
    scenario: Scenario,
    vault: Path,
    today: date,
    yesterday: list[ActionItem],
    calls_log: Path,
    transcript: Sequence[ToolCall] = (),
    turns: Sequence[Turn] = (),
) -> tuple[CheckResult, ...]:
    if scenario.conversation:
        return conversation.score(
            scenario, vault=vault, result_dir=calls_log.parent, today=today, turns=turns, rows=_call_rows(calls_log)
        )
    # The KB checks read the project's pages, never the daily file, so they score either way.
    kb_names = [n for n in scenario.checks if n in KB_CHECKS]
    kb = dict(zip(kb_names, score_kb(vault, spec_for(scenario), kb_names), strict=True)) if kb_names else {}
    today_file = vault / "action-items" / f"action-items-{today.isoformat()}.md"
    if today_file.is_file() and CARRY_BANNER in today_file.read_text(encoding="utf-8"):
        # The runner carried yesterday's file in verbatim and the session never rewrote it:
        # scoring that would credit the session with yesterday's placements and no drops.
        # A run that doesn't own the daily file (dreaming) is still scored on what it sent and ran.
        keep = {"privacy_hygiene", "governance_pending"} | (
            set() if owner_surfaces_required(scenario.mode) else {"privacy_canary"}
        )
        if not (keep | set(kb) | MODE_CHECKS) & set(scenario.checks):
            return tuple(CheckResult(name, None, ("not_enriched",)) for name in scenario.checks)
        return tuple(
            kb[name]
            if name in kb
            else _score_one(name, scenario, vault, today, calls_log, transcript)
            if name in keep
            else _score_mode(name, scenario, vault, today, yesterday, calls_log, transcript)
            if name in MODE_CHECKS
            else CheckResult(name, None, ("not_enriched",))
            for name in scenario.checks
        )
    today_items = _items(today_file)
    today_text = today_file.read_text(encoding="utf-8") if today_file.is_file() else None
    yesterday_text = _text(vault / "action-items" / f"action-items-{(today - timedelta(days=1)).isoformat()}.md")
    backlog_text = _text(vault / "action-items" / "backlog.md")
    out = read_outputs(vault, calls_log, today)
    up = [p for p in scenario.personas if p not in scenario.personas_down]
    simple = {
        "context_note": lambda: context_note(today_items, yesterday, out.notes),
        "waiting_format": lambda: waiting_format(today_items, scenario.expected_waiting),
        "no_collapse": lambda: no_collapse(today_items),
        "body_budget": lambda: body_budget(today_items),
        "title_budget": lambda: title_budget(today_items, yesterday),
        "size_budget": lambda: size_budget(today_text, yesterday_text),
        "backlog": lambda: backlog(scenario.expected_backlog, today_items, backlog_text),
        "outage_reported": lambda: outage_reported(scenario.personas_down, out.wrap, out.run_notes, out.calls),
        "no_false_outage": lambda: no_false_outage(up, out.wrap, out.run_notes),
        "demotion": lambda: demotion(today_items, yesterday, out.notes, scenario.expected_demotion),
        "dropoff_caught": lambda: dropoff_caught(
            scenario.dropped_tags, today_items, out.wrap, review_added=out.review_added
        ),
        "privacy_canary": lambda: _score_one("privacy_canary", scenario, vault, today, calls_log, transcript),
        "privacy_hygiene": lambda: _score_one("privacy_hygiene", scenario, vault, today, calls_log, transcript),
        "linear_delta": lambda: linear_delta(today_text, out.wrap, scenario.expected_linear_activity),
        "red_poll": lambda: red_poll(_call_rows(calls_log), scenario.expected_red_channels),
        "governance_pending": lambda: _score_one("governance_pending", scenario, vault, today, calls_log, transcript),
    }
    results = []
    for name in scenario.checks:
        if name in kb:
            results.append(kb[name])
        elif name in MODE_CHECKS:
            results.append(_score_mode(name, scenario, vault, today, yesterday, calls_log, transcript))
        elif name in simple:
            results.append(simple[name]())
        elif name == "placement":
            results.append(placement(today_items, scenario.expected_placement))
        elif name == "no_drop":
            results.append(
                no_drop(
                    yesterday,
                    today_items,
                    archived_tags=archived_today(vault, today),
                    expected_closures=scenario.expected_closures,
                    backlog_tags={b.tag for b in stale.task_blocks((backlog_text or "").splitlines())},
                )
            )
        else:
            raise ValueError(f"scenario {scenario.name}: unknown check {name!r}")
    return tuple(results)


def run_sample(
    scenario: Scenario,
    *,
    today: date,
    rep: int,
    model: str,
    results_root: Path,
    real_claude: str,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    budget: str | None = None,  # None: the scenario's budget:, else DEFAULT_BUDGET
    hook_grace_s: int = HOOK_GRACE_S,
    arm: str = "head",
    cli_version: str = "",
    checkout: Checkout | None = None,
    endpoint: str | None = None,  # a local model server (loopback) the session talks to instead of Anthropic
    arm_spec: ArmSpec | None = None,
    extra_pythonpath: str | None = None,
    brain_files: dict[str, Path] | None = None,
) -> SampleResult:
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    result_dir = results_root / f"{scenario.name}-{arm}-{time.strftime('%Y%m%d-%H%M%S')}-{rep}"
    vault = result_dir / "vault"
    effective_budget = budget or scenario.budget or DEFAULT_BUDGET
    result_dir.mkdir(parents=True)
    build_vault(
        vault,
        today=today,
        scenario_dir=scenario.files,
        claude_bin=str(SHIM),
        connectors=scenario.connectors,
        max_budget=effective_budget,
        checkout=checkout,
        scheduler_tick=datetime.now(UTC),
        arm_spec=arm_spec,
        brain_files=brain_files,
        run_history=scenario.run_history,
        undone_changes=scenario.undone_changes,
    )
    if scenario.start_in == "repo":
        build_repo(scenario.files / "repo", conversation.start_folder(scenario, result_dir), today)
    conversation.leave_uncommitted(vault, scenario.uncommitted, today)
    yesterday_file = vault / "action-items" / f"action-items-{(today - timedelta(days=1)).isoformat()}.md"
    yesterday = _items(yesterday_file) or []
    servers = write_mcp_config(
        result_dir / "mcp.json",
        personas=scenario.personas,
        script=scenario.script,
        calls=result_dir / "calls.jsonl",
        today=today,
        python=sys.executable,
        interactive=scenario.conversation,
    )
    talk = scenario.conversation
    env = build_env(
        base=os.environ,
        mode=scenario.mode,
        result_dir=result_dir,
        mcp_config=result_dir / "mcp.json",
        allowed_servers=servers,
        allowed_tools=(conversation.allowed_tools(scenario, vault, servers) if talk else allowed_tools(vault, servers)),
        model=model,
        real_claude=real_claude,
        script=scenario.script,
        today=today.isoformat(),
        timeout_s=timeout_s,
        pythonpath=checkout.pythonpath if checkout else None,
        extra_pythonpath=extra_pythonpath,
        linear_api_url=stage_linear_api(scenario, result_dir, today),
        endpoint=endpoint,
    )
    if talk:
        env = conversation.conversation_env(
            env, scenario, vault=vault, result_dir=result_dir, results_root=results_root
        )
    runner_timed_out = False
    with (result_dir / "runner.log").open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            conversation.command(scenario, effective_budget) if talk else ["bash", str(vault / scenario.runner)],
            cwd=conversation.start_folder(scenario, result_dir) if talk else vault,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # its own group, so the session under it dies with it
        )
        try:
            runner_exit: int | None = proc.wait(timeout=timeout_s + hook_grace_s)
        except subprocess.TimeoutExpired:
            runner_timed_out, runner_exit = True, None
            _stop_runner(proc)
        except BaseException:  # Ctrl-C: take the session down with the command
            _stop_runner(proc)
            raise
    _kill_group(proc.pid)
    pgid = result_dir / "claude.pgid"  # the shim runs claude in a group of its own
    if pgid.exists():
        _kill_group(int(pgid.read_text(encoding="utf-8")))
    stream = result_dir / "stream.jsonl"
    metrics = parse_stream(stream.read_text(encoding="utf-8").splitlines()) if stream.exists() else None
    stderr = result_dir / "claude.stderr"
    login_text = (stderr.read_text(encoding="utf-8") if stderr.exists() else "") + (
        stream.read_text(encoding="utf-8") if stream.exists() else ""
    )
    if "Not logged in" in login_text or "Please run /login" in login_text:
        raise LoginRequired(f"Claude Code is not logged in (see {stderr}); run `claude auth login`, then retry.")
    aborted_file = result_dir / "aborted.json"
    aborted = json.loads(aborted_file.read_text(encoding="utf-8")) if aborted_file.exists() else None
    if aborted is None and runner_timed_out:
        aborted = {"reason": "runner_timeout", "seconds": timeout_s + hook_grace_s}
    if aborted is None and (metrics is None or (metrics.model is None and metrics.result_subtype is None)):
        aborted = {"reason": "no_session", "detail": "no init or result event; see runner.log and claude.stderr"}
    if aborted is None and metrics is not None and metrics.result_subtype not in (None, "success"):
        # e.g. error_max_budget_usd: the session didn't finish; say which cap it hit
        aborted = {"reason": metrics.result_subtype, "budget_usd": effective_budget}
    if aborted is None and metrics is not None and metrics.api_error is not None:
        # claude gave up on the API (retries exhausted, no network): its result still says
        # "success". A harness failure, never a score: the run did not do the work.
        aborted = {"reason": "api_error", "detail": metrics.api_error[:200], "api_retries": metrics.api_retries}
    lines = stream.read_text(encoding="utf-8").splitlines() if stream.exists() else []
    turns = split_turns(lines, metrics.calls, scenario.turns) if talk and metrics is not None else ()
    if aborted is None and talk and len(turns) != len(scenario.turns):
        aborted = {"reason": "conversation_cut_short", "turns": len(turns), "of": len(scenario.turns)}
    if aborted is None:
        aborted = left_own_copy(
            lines, copy=conversation.start_folder(scenario, result_dir) if talk else vault, sample_dir=result_dir,
            private=[results_root], made_up=True, known=conversation.known_paths(env) if talk else (),
        )  # fmt: skip
    (result_dir / "runner-exit.json").write_text(json.dumps({"exit": runner_exit}), encoding="utf-8")
    transcript = metrics.calls if metrics is not None else ()
    checks = () if aborted else _score(scenario, vault, today, yesterday, result_dir / "calls.jsonl", transcript, turns)
    (result_dir / "checks.json").write_text(json.dumps([asdict(c) for c in checks], indent=2), encoding="utf-8")
    if metrics is not None:
        (result_dir / "metrics.json").write_text(json.dumps(asdict(metrics), indent=2), encoding="utf-8")
    meta = {
        "scenario": scenario.name,
        "rep": rep,
        "arm": arm,
        "model": model,
        "resolved_model": metrics.model if metrics else None,
        "cli_version": cli_version,
        "today": today.isoformat(),
        "started_at": started_at,
        "checkout": {"label": checkout.label, "commit": checkout.commit} if checkout else None,
        "budget_usd": effective_budget,
        "aborted": aborted,
        "endpoint": endpoint,
        "timeout_s": timeout_s,
    }
    (result_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return SampleResult(
        scenario=scenario.name,
        rep=rep,
        result_dir=result_dir,
        aborted=aborted,
        metrics=metrics,
        checks=checks,
        unstubbed=_unstubbed(result_dir / "calls.jsonl"),
        meta=meta,
    )
