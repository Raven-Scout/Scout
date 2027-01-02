"""Read what :mod:`scout.maintainer.waiting` needs through the GitHub CLI's own sign-in.

Every call is a ``GET``, so nothing here can write to a repository. The answers hold issue bodies and comments; only
the fields the rules name are looked at, and none of that text leaves this module.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from scout.maintainer.waiting import (
    Elsewhere,
    Reason,
    Waiting,
    in_order,
    is_bot,
    login,
    needs_timeline,
    parse_time,
    place_issue,
    place_pr,
)

SCHEMA_VERSION = 1
DAYS = 90
DEADLINE_S = 60.0
CALL_TIMEOUT_S = 15.0
MAX_REPOS = 10
PAGE = 100
LIST_PAGES = 3
TIMELINE_PAGES = 10
WORKERS = 6
REPO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}")
_BAD_CHECKS = frozenset({"failure", "timed_out", "startup_failure", "cancelled"})


class GitHubError(Exception):
    """A call failed. The message is ours: gh's own words can hold anything the server said."""

    def __init__(self, message: str, *, missing: bool = False) -> None:
        super().__init__(message)
        self.missing = missing


class CannotStart(GitHubError):
    """Nothing can be read at all: no gh, or no sign-in."""


Get = Callable[[str], Any]


def gh_get(path: str, *, timeout: float = CALL_TIMEOUT_S) -> Any:
    """``GET`` one API path with the user's gh sign-in."""
    argv = ["gh", "api", "--method", "GET", "-H", "Accept: application/vnd.github+json", path]
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitHubError("GitHub took too long to answer") from exc
    except OSError as exc:
        raise CannotStart("the GitHub CLI didn't start") from exc
    if done.returncode != 0:
        status = re.search(r"\(HTTP (\d{3})\)", done.stderr)
        code = status.group(1) if status else ""
        if code == "404":
            raise GitHubError("GitHub says it isn't there, or your sign-in can't see it", missing=True)
        if code in ("403", "429"):
            raise GitHubError(f"GitHub refused (HTTP {code}): a rate limit, or a permission your sign-in lacks")
        if code == "401" or "gh auth login" in done.stderr:
            raise CannotStart("you aren't signed in to GitHub: run `gh auth login`")
        raise GitHubError(f"the call failed (HTTP {code})" if code else "GitHub couldn't be reached")
    try:
        return json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise GitHubError("GitHub's answer couldn't be read") from exc


@dataclass(frozen=True)
class Problem:
    where: str
    message: str


@dataclass
class Report:
    me: str
    repos: list[str]
    items: list[Waiting] = field(default_factory=list)
    elsewhere: Counter[str] = field(default_factory=Counter)
    problems: list[Problem] = field(default_factory=list)

    def to_json(self, now: datetime, *, limit: int | None = None) -> dict[str, Any]:
        rows = self.items if limit is None else self.items[:limit]
        return {
            "schema_version": SCHEMA_VERSION,
            "read_at": now.isoformat(timespec="seconds"),
            "login": self.me,
            "repos": self.repos,
            "rows": [
                {
                    "ref": i.ref,
                    "kind": "pull_request" if i.is_pr else "issue",
                    "reason": i.reason.value,
                    "title": i.title,
                    "author": i.author,
                    "newcomer": i.newcomer,
                    "who": i.who,
                    "since": i.since.isoformat(),
                    "days": max(0, (now - i.since).days),
                    "note": i.note,
                    "url": i.url,
                }
                for i in rows
            ],
            "total": len(self.items),
            "elsewhere": dict(sorted(self.elsewhere.items())),
            "problems": [{"where": p.where, "message": p.message} for p in self.problems],
        }


class _Reader:
    """Bounded reads: past the deadline every call fails, so a run ends with what it has."""

    def __init__(self, get: Get, deadline: float) -> None:
        self._get = get
        self._deadline = deadline

    def get(self, path: str) -> Any:
        if time.monotonic() > self._deadline:
            raise GitHubError("ran out of time")
        return self._get(path)

    def rows(self, path: str) -> list[dict[str, Any]]:
        raw = self.get(path)
        if not isinstance(raw, list):
            raise GitHubError("GitHub's answer couldn't be read")
        return [r for r in raw if isinstance(r, dict)]

    def pages(self, path: str, most: int) -> tuple[list[dict[str, Any]], bool]:
        """Up to ``most`` pages, and whether that was all of them."""
        sep = "&" if "?" in path else "?"
        out: list[dict[str, Any]] = []
        for page in range(1, most + 1):
            rows = self.rows(f"{path}{sep}per_page={PAGE}&page={page}")
            out += rows
            if len(rows) < PAGE:
                return out, True
        return out, False


def parse_repos(text: str) -> list[str]:
    """The ``owner/name`` entries in a comma or space separated list, each once; anything else is left out."""
    out: dict[str, str] = {}
    for part in re.split(r"[\s,]+", text):
        name = part.removeprefix("https://github.com/").removesuffix(".git").strip("/")
        if REPO_NAME.fullmatch(name):
            out.setdefault(name.lower(), name)
    return list(out.values())


def _own_repos(read: _Reader, problems: list[Problem]) -> list[str]:
    """Public repositories the user can merge in, the most recently pushed first."""
    rows, _ = read.pages("user/repos?affiliation=owner,collaborator,organization_member&sort=pushed", 1)
    names = [
        str(r.get("full_name"))
        for r in rows
        if not (r.get("private") or r.get("archived") or r.get("fork") or r.get("disabled"))
        and isinstance(r.get("permissions"), dict)
        and r["permissions"].get("push")
        and r.get("open_issues_count")  # GitHub counts pull requests in it
        and REPO_NAME.fullmatch(str(r.get("full_name")))
    ]
    if len(names) > MAX_REPOS:
        left = len(names) - MAX_REPOS
        problems.append(Problem("your repositories", f"{left} more were left out; name the ones you want with --repo"))
    return names[:MAX_REPOS]


def _sha(pr: Mapping[str, Any]) -> str:
    head = pr.get("head")
    sha = str(head.get("sha")) if isinstance(head, dict) else ""
    return sha if re.fullmatch(r"[0-9a-f]{40,64}", sha) else ""


def _checks_held(read: _Reader, item: Waiting, pr: Mapping[str, Any]) -> bool:
    """Whether GitHub holds a newcomer's checks until a maintainer lets them run. The check list doesn't show it."""
    sha = _sha(pr)
    if not (item.newcomer and sha):
        return False
    raw = read.get(f"repos/{item.repo}/actions/runs?head_sha={sha}&per_page={PAGE}")
    runs = raw.get("workflow_runs") if isinstance(raw, dict) else None
    return any(isinstance(r, dict) and r.get("conclusion") == "action_required" for r in runs or [])


def _merge_note(read: _Reader, item: Waiting, pr: Mapping[str, Any]) -> str:
    """What still stops an approved pull request, in GitHub's own terms; empty when nothing does."""
    full = read.get(f"repos/{item.repo}/pulls/{item.number}")
    state = full.get("mergeable_state") if isinstance(full, dict) else ""
    if state == "dirty":
        return "it conflicts with the branch it goes into"
    if sha := _sha(pr):
        raw = read.get(f"repos/{item.repo}/commits/{sha}/check-runs?per_page={PAGE}")
        runs = [r for r in raw.get("check_runs") or [] if isinstance(r, dict)] if isinstance(raw, dict) else []
        status = read.get(f"repos/{item.repo}/commits/{sha}/status")
        old = status.get("state") if isinstance(status, dict) and status.get("statuses") else ""
        if old in ("failure", "error") or any(r.get("conclusion") in _BAD_CHECKS for r in runs):
            return "a check fails"
        if old == "pending" or any(r.get("status") != "completed" for r in runs):
            return "checks are still running"
    return "GitHub still blocks the merge" if state == "blocked" else ""


def _with_note(read: _Reader, item: Waiting, pr: Mapping[str, Any]) -> Waiting:
    """``item`` with what else holds it up. A failed look says so in the note: the item itself is known."""
    try:
        return _noted(read, item, pr)
    except CannotStart:
        raise
    except GitHubError:
        unread = "its checks couldn't be read"
        return replace(item, note=f"{item.note}; {unread}" if item.note else unread)


def _noted(read: _Reader, item: Waiting, pr: Mapping[str, Any]) -> Waiting:
    if _checks_held(read, item, pr):
        held = "its checks wait for a maintainer to let them run"
        return replace(item, note=f"{item.note}; {held}" if item.note else held)
    if item.reason is Reason.READY_TO_MERGE:
        return replace(item, note=_merge_note(read, item, pr))
    return item


def _read_repo(
    read: _Reader, pool: ThreadPoolExecutor, repo: str, me: str, now: datetime, days: int, report: Report
) -> None:
    oldest = now - timedelta(days=days)

    def recent(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            if (parse_time(r.get("updated_at")) or now) < oldest:
                report.elsewhere["older"] += 1
            elif isinstance(r.get("number"), int):
                out.append(r)
        return out

    listing = "state=open&sort=updated&direction=desc"
    prs, all_prs = read.pages(f"repos/{repo}/pulls?{listing}", LIST_PAGES)
    mixed, all_issues = read.pages(f"repos/{repo}/issues?{listing}", LIST_PAGES)
    if not (all_prs and all_issues):
        report.problems.append(Problem(repo, "only the most recently active items were read"))

    def one_pr(pr: dict[str, Any]) -> Waiting | Elsewhere:
        events: list[dict[str, Any]] = []
        if needs_timeline(pr, me):
            events, whole = read.pages(f"repos/{repo}/issues/{pr['number']}/timeline", TIMELINE_PAGES)
            if not whole:
                raise GitHubError("its history is too long to read")
        place = place_pr(repo, pr, events, me=me, now=now)
        return _with_note(read, place, pr) if isinstance(place, Waiting) else place

    def one_issue(issue: dict[str, Any]) -> Waiting | Elsewhere:
        count = issue.get("comments")
        comments: list[dict[str, Any]] = []
        if isinstance(count, int) and count > 0 and not is_bot(issue.get("user")):
            last = (count - 1) // PAGE + 1
            path = f"repos/{repo}/issues/{issue['number']}/comments?per_page={PAGE}&page="
            comments = read.rows(f"{path}{last}")
            if last > 1:  # the last page can hold one comment
                comments = read.rows(f"{path}{last - 1}") + comments
        return place_issue(repo, issue, comments, me=me, now=now)

    jobs = [(f"{repo}#{p['number']}", pool.submit(one_pr, p)) for p in recent(prs)]
    jobs += [
        (f"{repo}#{i['number']}", pool.submit(one_issue, i))
        for i in recent(r for r in mixed if "pull_request" not in r)
    ]
    for ref, job in jobs:
        try:
            place = job.result()
        except GitHubError as exc:
            report.problems.append(Problem(ref, str(exc)))
            continue
        if isinstance(place, Waiting):
            report.items.append(place)
        else:
            report.elsewhere[place.value] += 1


def read_waiting(
    repos: Sequence[str] = (),
    *,
    now: datetime,
    days: int = DAYS,
    public_only: bool = False,
    get: Get | None = None,
    me: str = "",
    deadline_s: float = DEADLINE_S,
) -> Report:
    """What waits on the signed-in user in ``repos``, or in the public ones they can merge in when none are named.

    ``public_only`` leaves a private repository out. Raises :class:`CannotStart` when nothing can be read; anything
    smaller is a problem in the report, so an empty list is never a failed read in disguise.
    """
    if get is None:
        if shutil.which("gh") is None:
            raise CannotStart("the GitHub CLI isn't installed: see https://cli.github.com, then run `gh auth login`")
        get = gh_get
    read = _Reader(get, time.monotonic() + deadline_s)
    if not me:
        me = login(read.get("user"))
    report = Report(me=me, repos=[])
    names = list(repos)[:MAX_REPOS]
    if len(repos) > MAX_REPOS:
        report.problems.append(Problem("your repositories", f"only the first {MAX_REPOS} were read"))
    named = bool(names)
    if not named:
        names = _own_repos(read, report.problems)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for repo in names:
            try:
                if named:
                    about = read.get(f"repos/{repo}")
                    if not isinstance(about, dict):
                        raise GitHubError("GitHub's answer couldn't be read")
                    if public_only and about.get("private") is not False:
                        continue
                    can = about.get("permissions")
                    if not (isinstance(can, dict) and can.get("push")):
                        report.problems.append(Problem(repo, "left out: you can't merge there"))
                        continue
                _read_repo(read, pool, repo, me, now, days, report)
                report.repos.append(repo)
            except CannotStart:
                raise
            except GitHubError as exc:
                report.problems.append(Problem(repo, str(exc)))
    report.items = in_order(report.items)
    return report
