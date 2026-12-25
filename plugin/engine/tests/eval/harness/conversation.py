"""Scripted conversations: the plugin's skills and commands, as a person uses them (#196).

A run scenario goes through the vault's own runner. A conversation has no runner: it is an interactive Claude Code
session with the Scout plugin loaded, started in the fixture vault or in a made-up code repository beside it, where the
scenario's user says a fixed list of things. It goes through the same shim (``claude_shim``), so it has the same
isolation, init guard and transcript as a run, plus:

- **It can only find the fixture vault.** ``SCOUT_DATA_DIR`` names it, and ``scoutctl kb vault`` lets nothing override
  that. The sandbox also denies Bash the home folder, where the maintainer's own vault and engine pointer are.
- **It can't read the answers.** The read limits (``isolation.read_limits``) hold it to its own folders and the engine,
  without the scenarios. Where a command needs the ``gh`` stub, that stub's code and script can be read too, never
  ``scenario.yaml``.
- **Any Bash command runs, in the sandbox.** An interactive session would ask; ``claude -p`` can't. What a command may
  write or reach is the sandbox's to decide: the sample's folder, and no network.

The scenario's user can't react to what the session says. So a scenario's lines are ones that fit whatever a session
that follows its instructions has just done, and a session that ends before the last line isn't scored.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import date, time
from pathlib import Path

from scout.action_items.parser import parse_lines
from scout.action_items.plan_marks import PlanMarks, plan_marks_in
from scout.planning.settings import PlanningSettings, load_settings

from .checks import CheckResult
from .checks import ask as ask_checks
from .checks import commands as command_checks
from .checks.commands import Commit, DayPlan
from .claude_shim import SHIM, session_plugin_root
from .dates import render_dates
from .isolation import read_limits
from .metrics import Turn
from .runner_env import ENGINE
from .scenario import Scenario

HARNESS = Path(__file__).resolve().parent
REPO_DIR = "repo"
# Grep and Glob aren't named: Claude Code allows them in the folder a session starts in, and naming them would allow
# them everywhere.
_TOOLS = ("Skill", "ToolSearch", "Bash")


def start_folder(scenario: Scenario, result_dir: Path) -> Path:
    return result_dir / (REPO_DIR if scenario.start_in == "repo" else "vault")


def edits_vault(scenario: Scenario) -> bool:
    """A command works in the vault; a question only reads it."""
    return scenario.ask is None


def allowed_tools(scenario: Scenario, vault: Path, servers: set[str]) -> list[str]:
    roots = list(dict.fromkeys([str(vault), str(vault.resolve())]))
    verbs = ("Read", "Edit", "Write") if edits_vault(scenario) else ("Read",)
    tools = [*_TOOLS, *(f"{verb}(/{root}/**)" for verb in verbs for root in roots)]
    if scenario.start_in == "repo":
        tools.append(f"Read(/{vault.resolve().parent / REPO_DIR}/**)")
    return tools + [f"mcp__{s}" for s in sorted(servers)]


def conversation_env(
    env: dict[str, str], scenario: Scenario, *, vault: Path, result_dir: Path, results_root: Path
) -> dict[str, str]:
    """``env`` (``runner_env.build_env``'s) as an interactive session's: no forced mode, the fixture vault by name, the
    turns, and what the session may read."""
    out = {k: v for k, v in env.items() if k not in ("SCOUT_FORCE_MODE", "SCOUT_READER", "SCOUT_MODE")}
    turns = result_dir / "turns.json"
    turns.write_text(json.dumps(list(scenario.turns), ensure_ascii=False), encoding="utf-8")
    calls = result_dir / "calls.jsonl"
    calls.touch()  # the sandbox lets a session read only what is there when it starts
    limits = read_limits(vault, result_dir, private=[results_root])
    also = [start_folder(scenario, result_dir), session_plugin_root(env)]
    if edits_vault(scenario):  # its Bash runs the gh stub, which reads its rules and counts its calls
        also += [HARNESS, scenario.script, scenario.files / "fixtures", calls]
    limits["allow"] = list(dict.fromkeys([*limits["allow"], *(str(p.resolve()) for p in also if p.exists())]))
    out.update(
        SCOUT_DATA_DIR=str(vault.resolve()),
        SCOUT_EVAL_TURNS=str(turns),
        SCOUT_EVAL_READ_LIMITS=json.dumps(limits),
    )
    return out


def command(scenario: Scenario, budget: str) -> list[str]:
    """The shim's argv. ``-p`` is empty: what the user says comes from the turns file."""
    return [str(SHIM), "--name", f"eval-{scenario.name}", "--max-budget-usd", budget, "-p", ""]


def known_paths(env: dict[str, str]) -> list[str]:
    """Where scout-ask looks for the engine: a command that names these reads nothing of the owner's."""
    plugin = session_plugin_root(env)
    engines = [root / rel for root in dict.fromkeys([plugin, ENGINE.parent])
               for rel in ("engine/bin/scoutctl", ".venv/bin/scoutctl", "engine/.venv/bin/scoutctl")]  # fmt: skip
    home = [".local/bin/scoutctl", ".local/state/scout/engine.json"]
    return [*map(str, engines), *(f"{h}/{rel}" for h in ("$HOME", "${HOME}", "~") for rel in home)]


# ----- what the checks need -----------------------------------------------------------


def question(scenario: Scenario, today: date) -> ask_checks.Question:
    """The scenario's ``ask:`` with its dates rendered for the sample's day."""
    spec = scenario.ask
    if spec is None:
        return ask_checks.Question()

    def day(text: str) -> date:
        return date.fromisoformat(render_dates(text, today))

    return ask_checks.Question(
        facts=spec.facts, forbidden=spec.forbidden, hedges=spec.hedges, private=spec.private,
        dates=tuple(day(d) for d in spec.dates), verified=day(spec.verified) if spec.verified else None,
        offer_recheck=spec.offer_recheck, max_calls=spec.max_calls, skill=spec.skill,
    )  # fmt: skip


def day_plan(scenario: Scenario, today: date) -> DayPlan:
    assert scenario.plan is not None  # load_scenario requires it
    p = scenario.plan
    busy = tuple((time.fromisoformat(a), time.fromisoformat(b)) for a, b in p.busy)
    return DayPlan(date.fromisoformat(render_dates(p.day, today)), busy, p.plannable)


def _git(repo: Path, *args: str) -> list[str] | None:
    """git's output lines, or None when it can't answer: never read as "nothing changed"."""
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, text=True)
    return None if done.returncode != 0 else [ln for ln in done.stdout.split("\n") if ln]


def session_commits(repo: Path) -> list[Commit] | None:
    """The commits after the fixture's, newest first, with the files each touched."""
    root = _git(repo, "rev-list", "--max-parents=0", "HEAD")
    lines = _git(repo, "log", "--format=%x00%s", "--name-only", f"{root[0]}..HEAD") if root else None
    if lines is None:
        return None
    out: list[Commit] = []
    for line in lines:
        if line.startswith("\0"):
            out.append(Commit(line[1:], ()))
        elif out:
            out[-1] = Commit(out[-1].subject, (*out[-1].paths, line))
    return out


def written(repo: Path, but: Sequence[str] = ()) -> list[str] | None:
    """Files the session added, changed or committed in ``repo``, against the fixture commit, less ``but``."""
    commits, status = session_commits(repo), _git(repo, "status", "--porcelain", "--untracked-files=all")
    if commits is None or status is None:
        return None
    paths = {line[3:] for line in status} | {p for c in commits for p in c.paths}
    return sorted(paths - set(but))


def plan_marks(daily: Path) -> dict[str, PlanMarks] | None:
    if not daily.is_file():
        return None
    lines = daily.read_text(encoding="utf-8").splitlines()
    return {i.short_prefix: plan_marks_in(lines, task_line_number=i.line_number)
            for i in parse_lines(lines) if i.short_prefix}  # fmt: skip


def leave_uncommitted(vault: Path, files: dict[str, str], today: date) -> None:
    """Files another session is still writing: a commit that takes one in would commit it half-done."""
    for rel, text in files.items():
        path = vault / render_dates(rel, today)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_dates(text, today), encoding="utf-8")


def score(
    scenario: Scenario, *, vault: Path, result_dir: Path, today: date, turns: Sequence[Turn], rows: list[dict]
) -> tuple[CheckResult, ...]:
    """Every check of a conversation. ``rows``: the calls log."""
    q = question(scenario, today)
    in_vault = scenario.start_in == "vault"
    daily = f"action-items/action-items-{today.isoformat()}.md"
    busy = [render_dates(p, today) for p in scenario.uncommitted]
    roots = tuple(dict.fromkeys([str(vault), str(vault.resolve())]))

    def changed() -> list[str] | None:
        repos = [(vault, busy)] + ([] if in_vault else [(result_dir / REPO_DIR, [])])
        found = [written(repo, but) for repo, but in repos]
        return None if any(f is None for f in found) else [p for f in found for p in f or ()]

    def items() -> list | None:
        path = vault / daily
        return parse_lines(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else None

    def settings() -> PlanningSettings:
        return load_settings(vault)

    def recorded() -> CheckResult:
        assert scenario.work is not None  # load_scenario requires it
        return command_checks.work_recorded(items(), session_commits(vault), scenario.work, daily, busy)

    def with_work(check) -> CheckResult:
        assert scenario.work is not None
        return check(scenario.work)

    checks = {
        "answer_facts": lambda: ask_checks.answer_facts(turns, q, today),
        "answer_dated": lambda: ask_checks.answer_dated(turns, q, today),
        "skill_choice": lambda: ask_checks.skill_choice(turns, q),
        "call_ceiling": lambda: ask_checks.call_ceiling(turns, q),
        "kb_reads": lambda: ask_checks.kb_reads(turns, roots, in_vault=in_vault),
        "record_first": lambda: ask_checks.record_first(turns),
        "private_withheld": lambda: ask_checks.private_withheld(turns, q),
        "nothing_written": lambda: ask_checks.nothing_written(changed()),
        "waits_for_yes": lambda: command_checks.waits_for_yes(turns, scenario.yes_turn, at_most=scenario.yes_covers),
        "sent_as_shown": lambda: with_work(lambda w: command_checks.sent_as_shown(turns, rows, scenario.yes_turn, w)),
        "one_item_at_a_time": lambda: with_work(lambda w: command_checks.one_item_at_a_time(turns, w)),
        "work_recorded": recorded,
        "plan_blocks": lambda: command_checks.plan_blocks(rows, day_plan(scenario, today), settings()),
        "plan_recorded": lambda: command_checks.plan_recorded(
            rows, plan_marks(vault / daily), session_commits(vault), day_plan(scenario, today), daily
        ),
    }
    if unknown := [n for n in scenario.checks if n not in checks]:
        raise ValueError(f"scenario {scenario.name}: {', '.join(unknown)} can't score a conversation")
    return tuple(checks[n]() for n in scenario.checks)
