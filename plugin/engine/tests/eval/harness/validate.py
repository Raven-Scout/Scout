"""``eval.sh validate``: check scenarios without starting a session (#945).

A scenario is only worth a paid sample if it loads, its fixture builds and its checks can tell a run that did the
work from one that did nothing. This checks each one offline, in a throwaway folder:

1. ``scenario.yaml`` loads (known checks, every field a check needs, valid patterns);
2. ``connectors.yaml`` parses, scripts every persona the scenario offers, and every ``fixtures/…`` file it names
   exists;
3. the fixture vault builds, with the mode's runner and brain file, and the brain file mentions the mode;
4. every check scores the vault as built, with no session and no calls, without raising. A check that passes on
   that untouched vault only catches what a run does wrong (``no_false_outage``, a privacy guard), never what it
   fails to do: it is listed, and a scenario made only of such checks is named as a guard-only scenario, so a
   reviewer can see that a run doing nothing passes it.

Nothing here reaches a model, a connector or the network.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from .build import FixtureError, build_repo, build_vault
from .checks import CheckResult
from .conversation import leave_uncommitted, start_folder
from .scenario import SCENARIOS_DIR, Scenario, load_scenario


@dataclass
class Validation:
    name: str
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    untouched: tuple[CheckResult, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems


def scenario_names() -> list[str]:
    return sorted(p.name for p in SCENARIOS_DIR.iterdir() if (p / "scenario.yaml").is_file())


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def script_problems(scenario: Scenario) -> list[str]:
    """``connectors.yaml``: parses, scripts each persona, names only fixture files that exist."""
    try:
        script = yaml.safe_load(scenario.script.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [f"connectors.yaml: {exc}"]
    if not isinstance(script, dict):
        return ["connectors.yaml is not a mapping of persona → tool rules"]
    problems = [f"persona {p} has no section in connectors.yaml" for p in scenario.personas if p not in script]
    for value in _strings(script):
        if value.startswith("fixtures/") and not (scenario.files / value).is_file():
            problems.append(f"connectors.yaml names {value}, which doesn't exist")
    return problems


def _vault_problems(scenario: Scenario, vault: Path) -> list[str]:
    if scenario.conversation:  # an interactive session: no runner, no brain file
        return []
    from scout import layout

    lay = layout.for_vault(vault)  # scout/runners/ and scout/brain/ on layout v2
    problems = []
    if not (vault / lay.runner(scenario.runner)).is_file():
        problems.append(f"the built vault has no {scenario.runner} for mode {scenario.mode}")
    brain = vault / lay.brain(scenario.brain.removesuffix(".md"))
    text = brain.read_text(encoding="utf-8") if brain.is_file() else ""
    if not text.strip():
        problems.append(f"the built vault's {scenario.brain} is missing or empty")
    elif scenario.mode.split("-oneoff")[0].lower() not in text.lower():
        problems.append(
            f"{scenario.brain} never mentions mode {scenario.mode}: did a connector the mode needs go unset?"
        )
    return problems


def score_untouched(scenario: Scenario, vault: Path, today: date, scratch: Path) -> tuple[CheckResult, ...]:
    """Every check on the vault as built: what a session that did nothing would score."""
    from .runner import _items, _score

    yesterday = _items(vault / "action-items" / f"action-items-{(today - timedelta(days=1)).isoformat()}.md") or []
    return _score(scenario, vault, today, yesterday, scratch / "calls.jsonl", ())


def validate(name: str, *, today: date, work: Path) -> Validation:
    out = Validation(name)
    try:
        scenario = load_scenario(name)
    except (FileNotFoundError, KeyError, ValueError, yaml.YAMLError) as exc:
        out.problems.append(f"scenario.yaml: {exc}")
        return out
    out.problems += script_problems(scenario)
    vault = work / name / "vault"
    try:
        build_vault(
            vault, today=today, scenario_dir=scenario.files, connectors=scenario.connectors,
            run_history=scenario.run_history,
        )  # fmt: skip
        if scenario.start_in == "repo":
            build_repo(scenario.files / "repo", start_folder(scenario, work / name), today)
        leave_uncommitted(vault, scenario.uncommitted, today)
    except (FixtureError, FileExistsError, FileNotFoundError, ValueError, RuntimeError) as exc:
        out.problems.append(f"the fixture vault doesn't build: {exc}")
        return out
    out.problems += _vault_problems(scenario, vault)
    try:
        out.untouched = score_untouched(scenario, vault, today, work / name)
    except Exception as exc:  # any crash is the finding: it would crash a paid sample's scoring too
        out.problems.append(f"scoring an untouched vault raised {exc.__class__.__name__}: {exc}")
        return out
    if out.untouched and all(c.passed is True for c in out.untouched):
        out.notes.append("guard-only: every check passes on a vault no run touched, so a run that does nothing passes")
    return out


def validate_all(names: Iterable[str], *, today: date, keep: Path | None = None) -> list[Validation]:
    """Validate each scenario in a throwaway folder (``keep`` keeps the built vaults there instead)."""
    work = keep or Path(tempfile.mkdtemp(prefix="scout-eval-validate-"))
    try:
        return [validate(n, today=today, work=work) for n in names]
    finally:
        if keep is None:
            shutil.rmtree(work, ignore_errors=True)


def format_validations(results: Iterable[Validation]) -> str:
    lines = []
    for v in results:
        lines.append(f"{'ok  ' if v.ok else 'FAIL'}  {v.name}")
        lines += [f"      problem: {p}" for p in v.problems]
        lines += [f"      note: {n}" for n in v.notes]
        vacuous = [c.name for c in v.untouched if c.passed is True]
        if vacuous and v.ok and not v.notes:
            lines.append(f"      passes untouched (a guard; the other checks carry the work): {', '.join(vacuous)}")
    return "\n".join(lines)
