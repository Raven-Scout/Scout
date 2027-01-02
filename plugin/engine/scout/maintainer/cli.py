"""``scoutctl github waiting``: the daily list, printed."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import typer

from scout.maintainer import fetch
from scout.maintainer.waiting import STUCK_DAYS, Reason, Waiting
from scout.plural import count

SHOWN = 15
HEADINGS = {
    Reason.REVIEW_REQUESTED: "Your review was asked for",
    Reason.CAME_BACK: "They answered; your turn again",
    Reason.READY_TO_MERGE: "Approved and not merged",
    Reason.CHANGES_REQUESTED: "Changes asked for on your own pull request",
    Reason.FIRST_REPLY: "No first reply yet",
    Reason.QUESTION: "Someone else commented, and nobody answered",
    Reason.STUCK: f"Stuck: quiet for {STUCK_DAYS} days or more since the project's last word (nudge, or close?)",
}
_ELSEWHERE = (
    ("teammate", "with another maintainer"),
    ("author", "waiting on the contributor"),
    ("draft", "in draft"),
    ("bot", "opened by bots"),
    ("nothing_open", "your team's own, with nothing to answer"),
    ("older", "with no activity in the window"),
)

github_app = typer.Typer(help="GitHub, for people who maintain projects there (uses your `gh` sign-in, reads only).")


@github_app.callback()
def _github() -> None:
    """Keeps ``waiting`` a subcommand while it is the only one."""


def ago(since: datetime, now: datetime) -> str:
    hours = max(0, int((now - since).total_seconds() // 3600))
    return (
        "in the last hour" if hours < 1 else f"{count(hours, 'hour') if hours < 48 else count(hours // 24, 'day')} ago"
    )


def _why(item: Waiting, now: datetime) -> str:
    when = ago(item.since, now)
    new = ", first time here" if item.newcomer else ""
    match item.reason:
        case Reason.REVIEW_REQUESTED:
            said = f"{item.who} asked {when}" if item.who != item.author else f"{item.author}{new}, asked {when}"
        case Reason.CAME_BACK:
            said = f"{item.who}{new if item.who == item.author else ''}, last active {when}"
        case Reason.READY_TO_MERGE:
            said = f"by {item.author}{new}; {item.who} approved {when}"
        case Reason.CHANGES_REQUESTED:
            said = f"{item.who} asked {when}"
        case Reason.FIRST_REPLY:
            said = f"{item.author}{new}, opened {when}"
        case Reason.QUESTION:
            said = f"{item.who} commented {when}"
        case Reason.STUCK:
            said = f"by {item.author}{new}; {item.who} wrote last, {when}"
    return f"{said} ({item.note})" if item.note else said


def render(report: fetch.Report, now: datetime, out: TextIO, *, limit: int | None = SHOWN) -> None:
    mine = [i for i in report.items if i.reason is not Reason.STUCK]
    where = count(len(report.repos), "repository", "repositories")
    if mine:
        print(f"{count(len(mine), 'thing waits', 'things wait')} on you in {where}.", file=out)
    elif report.repos:
        print(f"Nothing waits on you in {where}.", file=out)
    else:
        print("No repository was read.", file=out)
    shown = report.items if limit is None else report.items[:limit]
    for reason in Reason:
        group = [i for i in shown if i.reason is reason]
        if not group:
            continue
        print(f"\n{HEADINGS[reason]}", file=out)
        for i in group:
            print(f"  {i.ref}  {i.title}\n      {_why(i, now)}\n      {i.url}", file=out)
    print(file=out)
    if len(shown) < len(report.items):
        print(f"{len(report.items) - len(shown)} more: add --all.", file=out)
    rest = [f"{report.elsewhere[key]} {words}" for key, words in _ELSEWHERE if report.elsewhere.get(key)]
    if rest:
        print(f"Not listed: {', '.join(rest)}.", file=out)
    for p in report.problems:
        print(f"Not read in full: {p.where}: {p.message}.", file=out)


@github_app.command("waiting")
def waiting(
    repo: list[str] = typer.Option(
        [], "--repo", help="owner/name; repeat it. Default: the repos Scout was set up with."
    ),
    days: int = typer.Option(fetch.DAYS, "--days", min=1, max=365, help="Leave out what nobody touched for this long."),
    show_all: bool = typer.Option(False, "--all", help=f"Show every item, not the first {SHOWN}."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON document on stdout, nothing else."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="The Scout folder to read the repos from."),
) -> None:
    """List the pull requests and issues that wait on you as a maintainer. Reads only; no model, no Scout folder needed.

    With no --repo and no repos in your Scout folder, it looks at the public repositories you can merge in.
    """
    from scout import paths

    names = fetch.parse_repos(" ".join(repo))
    if repo and len(names) < len(repo):
        typer.echo("--repo takes owner/name, such as octocat/hello-world.", err=True)
        raise typer.Exit(2)
    now = datetime.now(UTC)
    try:
        report = fetch.read_waiting(names or configured_repos(paths.data_dir(data_dir)), now=now, days=days)
    except fetch.GitHubError as exc:
        typer.echo(f"Couldn't read GitHub: {exc}.", err=True)
        raise typer.Exit(1) from exc
    if as_json:
        typer.echo(json.dumps(report.to_json(now), indent=2, ensure_ascii=False))
    else:
        render(report, now, sys.stdout, limit=None if show_all else SHOWN)
    if not report.repos and report.problems:
        raise typer.Exit(1)


def configured_repos(vault: Path) -> list[str]:
    """The repositories setup asked for (``connectors.inputs.github_repos``); empty with no vault."""
    from scout import typed_config

    return fetch.parse_repos(typed_config.load(vault).get_str("connectors.inputs.github_repos"))
