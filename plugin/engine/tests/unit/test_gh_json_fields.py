"""Every ``gh … --json`` call asks only for fields that command has.

``gh`` refuses the whole call when one field is unknown (``Unknown JSON field: "repository"``), and a caller
that reads a failure as "nothing found" then loses the list without a word: the pre-session fetch and the
GitHub phase asked ``gh pr list`` for ``repository``, so every run started with no pull requests of the owner's.

No network and no ``gh`` here: ``FIELDS`` is checked against a fixed list per command.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from scout.scripts import release_ci
from scout.sessions import github as sessions_github

PLUGIN = Path(__file__).resolve().parents[3]

# From `gh <command> --help` (gh 2.102.0), JSON FIELDS. Not always the whole list: before you add a field or a
# command, check that `gh <command> --help` names it.
_ISSUE_SEARCH = (
    "assignees author authorAssociation body closedAt commentsCount createdAt id isLocked isPullRequest labels "
    "number repository state title updatedAt url"
)
_PR = (
    "author baseRefName body closedAt comments createdAt files headRefName isDraft latestReviews mergeStateStatus "
    "mergeable mergedAt number reviewDecision reviewRequests reviews state statusCheckRollup title updatedAt url"
)
FIELDS: dict[str, frozenset[str]] = {
    command: frozenset(fields.split())
    for command, fields in {
        "pr list": _PR,
        "pr view": _PR,
        "repo list": "createdAt isArchived isFork name nameWithOwner pushedAt updatedAt url",
        "run list": "conclusion createdAt databaseId event headBranch headSha name status url workflowName",
        "run view": "conclusion createdAt databaseId event headBranch headSha jobs name status url workflowName",
        "search issues": _ISSUE_SEARCH,
        "search prs": f"{_ISSUE_SEARCH} isDraft",
    }.items()
}
# A field list code passes by name, and the constant it names.
NAMED = {"GH_FIELDS": sessions_github.GH_FIELDS, "_FIELDS": release_ci._FIELDS}

PROMPT_DIRS = ("phases", "skills", "templates", "commands")
# One line, up to the end of an inline code span. The words between may hold a quoted `$(…)`, never a second call.
_IN_TEXT = re.compile(r"\bgh ([a-z]+ [a-z]+)\b((?:(?!\bgh )[^`\n])*?) --json[ =]([A-Za-z,]+)")


def unknown(command: str, fields: str) -> list[str]:
    """What is wrong with asking ``command`` for ``fields`` (comma-separated); [] when nothing is."""
    if command not in FIELDS:
        return [f"`gh {command}` has no field list here: add it from `gh {command} --help`"]
    return [f"`gh {command}` has no field {f!r}" for f in fields.split(",") if f not in FIELDS[command]]


def calls_in_text(text: str) -> list[tuple[str, str]]:
    """(command, fields) for each ``gh … --json`` in a prompt or a script."""
    return [(m.group(1), m.group(3)) for m in _IN_TEXT.finditer(text)]


def calls_in_code(source: str) -> list[tuple[str, str]]:
    """(command, fields) for each argument list with ``--json <fields>``: ``["gh", "pr", "view", …]``, or the same
    without ``gh`` for a helper that adds it. A list that starts with neither is another program's."""
    out = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.List | ast.Tuple):
            continue
        words = [e.value if isinstance(e, ast.Constant) else e for e in node.elts]
        named_gh = words[:1] == ["gh"]
        words = words[1:] if named_gh else words
        if "--json" not in words[2:] or not all(isinstance(w, str) for w in words[:2]):
            continue
        command = " ".join(words[:2])  # type: ignore[arg-type]
        if not named_gh and command not in FIELDS:
            continue
        value = words[words.index("--json") + 1]
        out.append((command, NAMED[value.id] if isinstance(value, ast.Name) else str(value)))
    return out


def test_prompts_and_scripts_ask_gh_for_fields_it_has() -> None:
    files = [p for d in PROMPT_DIRS for p in sorted((PLUGIN / d).rglob("*")) if p.is_file() and p.suffix != ".pyc"]
    calls = [(p, call) for p in files for call in calls_in_text(p.read_text(encoding="utf-8"))]
    wrong = [f"{p.relative_to(PLUGIN)}: {problem}" for p, call in calls for problem in unknown(*call)]
    assert not wrong, "\n".join(wrong)
    phase = PLUGIN / "phases" / "connectors" / "github.md"
    asked = len(re.findall(r"--json", phase.read_text(encoding="utf-8")))
    assert asked and sum(p == phase for p, _ in calls) == asked, "the scan missed a --json call in github.md"


def test_the_engine_asks_gh_for_fields_it_has() -> None:
    files = sorted((PLUGIN / "engine" / "scout").rglob("*.py"))
    calls = [(p, call) for p in files for call in calls_in_code(p.read_text(encoding="utf-8"))]
    wrong = [f"{p.relative_to(PLUGIN)}: {problem}" for p, call in calls for problem in unknown(*call)]
    assert not wrong, "\n".join(wrong)
    assert {p.name for p, _ in calls} >= {"pre_session_data.py", "release_ci.py", "github.py"}


@pytest.mark.parametrize(
    "calls",
    [
        calls_in_text("Run `gh pr list --author @me --json number,repository --limit 10` first."),
        calls_in_text("""gh pr list --search ">=$(python3 -c 'print(1)')" --json repository"""),
        calls_in_code('_gh_json(["pr", "list", "--author", "@me", "--json", "number,repository"])'),
        calls_in_code('run(["gh", "pr", "list", "--repo", repo, "--json", "repository"])'),
    ],
)
def test_the_scan_catches_a_field_the_command_lacks(calls: list[tuple[str, str]]) -> None:
    assert [problem for call in calls for problem in unknown(*call)] == ["`gh pr list` has no field 'repository'"]


def test_other_programs_json_flags_are_not_judged() -> None:
    assert calls_in_code('run([rg, "--json", "--no-config"]); run(["codex", "exec", "--json", "x"])') == []
    assert calls_in_text("scripts/scoutctl kb files --json lists them; `gh pr view N` shows one") == []
    assert unknown("issue list", "number") == [
        "`gh issue list` has no field list here: add it from `gh issue list --help`"
    ]
