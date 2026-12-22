"""``scoutctl github-counts``: which kinds of GitHub request scheduled runs make, and how often.

Counted from the transcripts Claude Code keeps of the vault's runs, each time the command is run. Nothing is stored
and no hook takes part, so counting can't slow, change or fail a run, and a run whose transcript Claude Code has
deleted (after about 30 days by default) is gone from the counts too.

A request is one ``gh`` command, read from the shell line by :mod:`scout.replay.shell`. Only its kind leaves this
module (:data:`KINDS`, else :data:`OTHER`): never an argument, a repository, a number, a search word or a path. A
request made inside a script isn't on the line, so the totals are a minimum; and a run can write its own
transcript, so they are a guide, not a record to rely on.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from scout import safe_write
from scout.hooks.run_context import mode_from_prompt
from scout.replay.shell import commands
from scout.replay.transcript import _GH_LOCAL, _api_options, _gh_api_kind, parse_tool_uses
from scout.scripts.run_cost import projects_dir, transcript_dirs

MAX_DAYS = 30
OTHER = "other"
KINDS = {
    "pr get": "One pull request",
    "pr find": "Pull requests by person",
    "pr list": "A repository's pull requests",
    "pr comments": "Comments and reviews",
    "issue get": "One issue",
    "issue find": "Issues assigned to someone",
    "commits": "Commits",
    "releases": "Releases",
    "repos": "Repositories",
    "checks": "Checks and workflow runs",
    OTHER: "Any other kind",
}
_ID = r"[^/]+"
_REPO = rf"repos/{_ID}/{_ID}"
# `gh api` reads by their endpoint's shape.
_ENDPOINTS = [
    (re.compile(shape), kind)
    for shape, kind in (
        (rf"{_REPO}/pulls/\d+", "pr get"),
        (rf"{_REPO}/pulls", "pr list"),
        (rf"{_REPO}/(pulls|issues)/(\d+/)?comments|{_REPO}/pulls/\d+/reviews", "pr comments"),
        (rf"{_REPO}/issues/\d+", "issue get"),
        (r"issues", "issue find"),
        (rf"{_REPO}/commits", "commits"),
        (rf"{_REPO}/releases(/latest|/\d+|/tags/{_ID})?", "releases"),
        (rf"{_REPO}|user/repos", "repos"),
        (rf"{_REPO}/actions/runs(/\d+(/jobs)?)?|{_REPO}/commits/{_ID}/(check-runs|check-suites|status)", "checks"),
    )
]
_PEOPLE = frozenset({"--involves", "--author", "--review-requested", "--reviewed-by"})
_GH = re.compile(r"\bgh\b")


def _option_names(args: Sequence[str]) -> set[str]:
    return {a.split("=", 1)[0] for a in args if a.startswith("-")}


def _command_words(args: Sequence[str]) -> list[str]:
    """The words before the first option, with ``-R REPO`` and ``--repo REPO`` left out wherever they are."""
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("-R", "--repo"):
            skip = True
        elif re.match(r"--repo=|-R.", arg):
            continue
        elif arg.startswith("-"):
            break
        else:
            words.append(arg)
    return words


def kind_of(words: Sequence[str]) -> str | None:
    """The kind of request a ``gh`` command makes (a :data:`KINDS` key), or None when it asks GitHub for nothing
    (its help, its own settings)."""
    args = words[1:]
    names = _option_names(args)
    if not args or names & {"--help", "-h", "--version"}:
        return None
    lead = _command_words(args)
    if not lead:
        return OTHER
    group, verb = (lead + [""])[:2]
    if group in _GH_LOCAL:
        return None
    if group == "api":
        return _api_kind(args[args.index("api") + 1 :])
    free_text = len(lead) > 2  # `search prs WORDS`
    match group, verb:
        case "pr", "view":
            return "pr comments" if names & {"--comments", "-c"} else "pr get"
        case ("pr", "list") | ("pr", "ls"):
            if names & {"--search", "-S"}:
                return OTHER
            return "pr find" if names & {"--author", "-A", "--assignee", "-a"} else "pr list"
        case "pr", "checks":
            return "checks"
        case "search", "prs":
            return "pr find" if names & _PEOPLE and not free_text else OTHER
        case "issue", "view":
            return "issue get"
        case ("issue", "list") | ("issue", "ls"):
            return "issue find" if names & {"--assignee", "-a"} and not names & {"--search", "-S"} else OTHER
        case "search", "issues":
            return "issue find" if "--assignee" in names and not free_text else OTHER
        case "search", "commits":
            return "commits" if "--author" in names and not free_text else OTHER
        case "release", "list" | "ls" | "view":
            return "releases"
        case "repo", "list" | "ls" | "view":
            return "repos"
        case "run", "list" | "ls" | "view" | "watch":
            return OTHER if names & {"--log", "--log-failed"} else "checks"
    return OTHER


def _api_kind(args: Sequence[str]) -> str:
    if _gh_api_kind(args) != "read":
        return OTHER
    plain, _options = _api_options(args)
    path = plain[0].split("?", 1)[0].removeprefix("https://api.github.com/").strip("/") if plain else ""
    return next((kind for shape, kind in _ENDPOINTS if shape.fullmatch(path)), OTHER)


@dataclass
class Counts:
    days: int
    runs: int = 0  # the runs whose transcripts are still there
    asked: int = 0  # those that made a request
    kinds: Counter[str] = field(default_factory=Counter)
    unread: int = 0  # transcript files that couldn't be read

    def as_dict(self) -> dict[str, Any]:
        return {
            "days": self.days,
            "runs": self.runs,
            "runs_with_requests": self.asked,
            "requests_at_least": self.kinds.total(),
            "kinds": {kind: self.kinds[kind] for kind in KINDS},
            "unread_transcripts": self.unread,
        }


def _session_files(main: Path) -> Iterator[Path]:
    """A session's transcript and its subagents'."""
    yield main
    yield from sorted((main.parent / main.stem / "subagents").rglob("agent-*.jsonl"))


def _open(path: Path) -> IO[str]:
    """A transcript, only when it is a regular file: a run can write here, and a FIFO would hang the command."""
    return safe_write.open_read(path, encoding="utf-8", errors="replace")


def _is_run(path: Path) -> bool:
    """Whether a transcript is a scheduled run's: started without a terminal (``claude -p``), its prompt naming the
    run's mode."""
    with _open(path) as lines:
        headless = any('"entrypoint":"sdk-cli"' in line.replace(" ", "") for line in itertools.islice(lines, 50))
    return headless and mode_from_prompt(path) is not None


def count(vault: Path, *, days: int, now: float | None = None, home: Path | None = None) -> Counts:
    """The requests the vault's runs made in the last ``days`` days."""
    since = (time.time() if now is None else now) - days * 86400
    counts = Counts(days)
    seen: set[str] = set()  # a resumed session starts with a copy of what came before
    for folder in transcript_dirs(vault, projects_dir(home)):
        for main in sorted(folder.glob("*.jsonl")):
            try:
                if main.stat().st_mtime < since or not _is_run(main):
                    continue
            except OSError:
                counts.unread += 1
                continue
            counts.runs += 1
            lines: list[str] = []
            for path in _session_files(main):
                try:
                    with _open(path) as fh:
                        lines += [line for line in fh if '"tool_use"' in line and _GH.search(line)]
                except OSError:
                    counts.unread += 1
            before = counts.kinds.total()
            for use in parse_tool_uses(lines):
                if use.name != "Bash" or use.ts is None or use.ts < since or use.uid in seen:
                    continue
                seen |= {use.uid} - {""}
                for command in commands(str(use.input.get("command", ""))):
                    if kind := kind_of(command.words):
                        counts.kinds[kind] += 1
            counts.asked += counts.kinds.total() > before
    return counts


def render(counts: Counts) -> list[str]:
    period = "the last day" if counts.days == 1 else f"the last {counts.days} days"
    if not counts.runs:
        return [f"No scheduled runs with a transcript in {period}."]
    total, runs = counts.kinds.total(), f"{counts.runs} scheduled run{'' if counts.runs == 1 else 's'}"
    lines = [f"GitHub requests in {period}: at least {total}, by {counts.asked} of {runs}."]
    width = max(map(len, KINDS.values()))
    lines += [f"  {label:<{width}}  {counts.kinds[kind]:>5}" for kind, label in KINDS.items()]
    lines.append("These totals are a minimum and a guide: a request made inside a script isn't counted.")
    if counts.unread:
        lines.append(f"Transcripts that couldn't be read: {counts.unread}.")
    return lines


def main(vault: Path, *, days: int, as_json: bool) -> int:
    from scout.scripts.privacy_migrate import headless_reason

    if why := headless_reason(os.environ):
        print(f"scoutctl github-counts: refused: {why}. It is for the owner only.", file=sys.stderr)
        return 2
    counts = count(vault, days=days)
    print(json.dumps(counts.as_dict(), indent=2) if as_json else "\n".join(render(counts)))
    return 0
