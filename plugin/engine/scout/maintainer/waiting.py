"""Whose move is it? The rules behind ``scoutctl github waiting``; no network, no model.

Each open pull request and issue is placed by who moved last: the person who opened it, or the project's team. Text
decides nothing. An issue or pull request is written by anyone on the internet, so its body and comments are never
kept, and the title is only shown: words such as "urgent" can't move an item up the list.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from scout.plain_text import one_line

TITLE_MAX = 120
STUCK_DAYS = 14
HANDOFF_DAYS = 3  # how long a first reply is left to the reviewer who was asked
# https://docs.github.com/en/graphql/reference/enums#commentauthorassociation
_TEAM = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_NEWCOMER = frozenset({"FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE"})
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,99})(?:\[bot\])?")
_NOBODY = "ghost"  # GitHub's own name for a deleted account
# What the author of a pull request does that hands it back to the team.
_AUTHOR_MOVES = frozenset({"commented", "reviewed", "line-commented", "head_ref_force_pushed", "ready_for_review"})
_TEAM_MOVES = frozenset({"commented", "reviewed", "line-commented"})


class Reason(StrEnum):
    """Why an item is on the list, in the order the list shows them."""

    REVIEW_REQUESTED = "review_requested"
    CAME_BACK = "came_back"
    READY_TO_MERGE = "ready_to_merge"
    CHANGES_REQUESTED = "changes_requested"
    FIRST_REPLY = "first_reply"
    QUESTION = "question"
    STUCK = "stuck"


ORDER = tuple(Reason)


class Elsewhere(StrEnum):
    """Why an item is not on the list."""

    DRAFT = "draft"
    BOT = "bot"
    TEAMMATE = "teammate"  # another maintainer has it
    AUTHOR = "author"  # the contributor's move
    NOTHING_OPEN = "nothing_open"  # the team's own item, and nobody is waiting for an answer


@dataclass(frozen=True)
class Waiting:
    repo: str
    number: int
    is_pr: bool
    title: str
    author: str
    reason: Reason
    since: datetime
    who: str  # the person whose move started the wait
    newcomer: bool = False  # a first pull request here
    note: str = ""

    @property
    def ref(self) -> str:
        return f"{self.repo}#{self.number}"

    @property
    def url(self) -> str:
        # Built here, never taken from the answer.
        return f"https://github.com/{self.repo}/{'pull' if self.is_pr else 'issues'}/{self.number}"


def parse_time(value: object) -> datetime | None:
    """A GitHub timestamp, or None when it isn't one."""
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo else None


def login(user: object) -> str:
    name = user.get("login") if isinstance(user, Mapping) else None
    return name if isinstance(name, str) and _LOGIN.fullmatch(name) else _NOBODY


def is_bot(user: object) -> bool:
    return isinstance(user, Mapping) and (user.get("type") == "Bot" or login(user).endswith("[bot]"))


def _same(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _on_team(raw: Mapping[str, Any], me: str) -> bool:
    return raw.get("author_association") in _TEAM or _same(login(raw.get("user")), me)


def _logins(users: object) -> list[str]:
    return [login(u) for u in users] if isinstance(users, list) else []


def _given_to_others(names: Sequence[str], me: str) -> bool:
    return bool(names) and not any(_same(n, me) for n in names)


@dataclass(frozen=True)
class _Move:
    at: datetime
    who: str
    team: bool
    review: str = ""  # approved, changes_requested, commented, dismissed


def _pr_moves(pr: Mapping[str, Any], events: Iterable[Mapping[str, Any]], me: str, now: datetime) -> list[_Move]:
    """The people's moves in a pull request's timeline, oldest first."""
    author = login(pr.get("user"))
    author_on_team = _on_team(pr, me)
    out: list[_Move] = []
    for e in events:
        kind = e.get("event")
        if kind == "committed":
            # No login on these. A merge commit is usually "Update branch", which either side presses.
            committer = e.get("committer")
            at = parse_time(committer.get("date")) if isinstance(committer, Mapping) else None
            parents = e.get("parents")
            if at and not (isinstance(parents, list) and len(parents) > 1):
                out.append(_Move(min(at, now), author, author_on_team))  # the date is the committer's own claim
            continue
        if kind not in _AUTHOR_MOVES:
            continue
        said = e
        if kind == "line-commented":
            comments = e.get("comments")
            said = comments[-1] if isinstance(comments, list) and comments else {}
        user = said.get("user") or said.get("actor")
        at = parse_time(said.get("submitted_at") or said.get("created_at"))
        if at is None or is_bot(user):
            continue
        who = login(user)
        team = author_on_team if _same(who, author) else said.get("author_association") in _TEAM or _same(who, me)
        if _same(who, author) or kind in _TEAM_MOVES:
            state = said.get("state")
            review = state.lower() if kind == "reviewed" and isinstance(state, str) else ""
            out.append(_Move(at, who, team, review))
    return sorted(out, key=lambda m: m.at)


def _verdicts(moves: Iterable[_Move]) -> dict[str, _Move]:
    """Each team reviewer's standing verdict; a later comment doesn't withdraw one."""
    out: dict[str, _Move] = {}
    for m in moves:
        if m.team and m.review in ("approved", "changes_requested"):
            out[m.who.lower()] = m
        elif m.review == "dismissed":
            out.pop(m.who.lower(), None)
    return out


def _requested_at(events: Iterable[Mapping[str, Any]], me: str) -> tuple[datetime | None, str]:
    at, who = None, ""
    for e in events:
        if e.get("event") == "review_requested" and _same(login(e.get("requested_reviewer")), me):
            at, who = parse_time(e.get("created_at")) or at, login(e.get("actor"))
    return at, who


def _item(
    repo: str, raw: Mapping[str, Any], reason: Reason, since: datetime, who: str, *, is_pr: bool, me: str
) -> Waiting:
    return Waiting(
        repo=repo,
        number=int(raw["number"]),
        is_pr=is_pr,
        title=one_line(raw.get("title"), limit=TITLE_MAX, default="(no title)"),
        author=login(raw.get("user")),
        reason=reason,
        since=since,
        who=who,
        newcomer=is_pr and raw.get("author_association") in _NEWCOMER and not _on_team(raw, me),
    )


def needs_timeline(pr: Mapping[str, Any], me: str) -> bool:
    """Whether placing ``pr`` needs its timeline; a teammate's pull request does only when it asks for ``me``."""
    if is_bot(pr.get("user")):
        return False
    asked = any(_same(n, me) for n in _logins(pr.get("requested_reviewers")))
    if asked:
        return True
    return not pr.get("draft") and (_same(login(pr.get("user")), me) or not _on_team(pr, me))


def place_pr(
    repo: str, pr: Mapping[str, Any], events: Sequence[Mapping[str, Any]], *, me: str, now: datetime
) -> Waiting | Elsewhere:
    """Where an open pull request belongs. ``READY_TO_MERGE`` still needs its checks looked at."""
    author = login(pr.get("user"))
    created = parse_time(pr.get("created_at")) or now
    reviewers = _logins(pr.get("requested_reviewers"))

    def row(reason: Reason, since: datetime, who: str) -> Waiting:
        return _item(repo, pr, reason, since, who, is_pr=True, me=me)

    if is_bot(pr.get("user")):
        return Elsewhere.BOT
    if any(_same(n, me) for n in reviewers):
        at, who = _requested_at(events, me)
        return row(Reason.REVIEW_REQUESTED, at or created, who or author)
    if pr.get("draft"):
        return Elsewhere.DRAFT

    mine = _same(author, me)
    if not mine and _on_team(pr, me):
        return Elsewhere.TEAMMATE
    moves = _pr_moves(pr, events, me, now)
    theirs = [m for m in moves if not _same(m.who, author)]
    own = [m for m in moves if _same(m.who, author)]
    last_own = max([m.at for m in own], default=created)
    verdicts = _verdicts(theirs)
    objections = [v for v in verdicts.values() if v.review == "changes_requested"]
    approvals = [v for v in verdicts.values() if v.review == "approved"]

    if mine:
        if any(o.at > last_own for o in objections):
            o = max(objections, key=lambda v: v.at)
            return row(Reason.CHANGES_REQUESTED, o.at, o.who)
        if approvals and not objections:
            a = max(approvals, key=lambda v: v.at)
            return row(Reason.READY_TO_MERGE, a.at, a.who)
        if theirs and theirs[-1].at > last_own:
            return row(Reason.CAME_BACK, theirs[-1].at, theirs[-1].who)
        return Elsewhere.NOTHING_OPEN

    team = [m for m in theirs if m.team]
    handlers = [m.who for m in team] or reviewers or _logins(pr.get("assignees"))
    if not team:
        ready = [parse_time(e.get("created_at")) for e in events if e.get("event") == "ready_for_review"]
        first = row(Reason.FIRST_REPLY, max([created, *(r for r in ready if r)]), author)
        if not _given_to_others(handlers, me):
            return first
        # A code owners file asks someone for every pull request, so being asked isn't an answer.
        if now - first.since < timedelta(days=HANDOFF_DAYS):
            return Elsewhere.TEAMMATE
        return replace(first, note=f"{handlers[0]} was asked")
    if last_own > team[-1].at:
        if _given_to_others(handlers, me):
            return Elsewhere.TEAMMATE
        return row(Reason.CAME_BACK, last_own, author)
    if approvals and not objections:
        a = max(approvals, key=lambda v: v.at)
        return row(Reason.READY_TO_MERGE, a.at, a.who)
    if now - team[-1].at >= timedelta(days=STUCK_DAYS) and not _given_to_others(handlers, me):
        return row(Reason.STUCK, team[-1].at, team[-1].who)
    return Elsewhere.AUTHOR


def place_issue(
    repo: str, issue: Mapping[str, Any], comments: Iterable[Mapping[str, Any]], *, me: str, now: datetime
) -> Waiting | Elsewhere:
    """Where an open issue belongs. ``comments`` are its newest, oldest first."""
    author = login(issue.get("user"))
    if is_bot(issue.get("user")):
        return Elsewhere.BOT
    moves = [
        _Move(at, login(c.get("user")), _on_team(c, me))
        for c in comments
        if not is_bot(c.get("user")) and (at := parse_time(c.get("created_at")))
    ]
    handlers = _logins(issue.get("assignees")) or [m.who for m in moves if m.team]
    ours = _on_team(issue, me)
    if ours and not handlers:
        handlers = [author]
    last = moves[-1] if moves else None
    if last is None or not any(m.team for m in moves):
        if ours and last is None:
            return Elsewhere.NOTHING_OPEN
        if _given_to_others(handlers, me):
            return Elsewhere.TEAMMATE
        if not ours:
            since = parse_time(issue.get("created_at")) or now
            return _item(repo, issue, Reason.FIRST_REPLY, since, author, is_pr=False, me=me)
    if last is None or last.team:
        return Elsewhere.NOTHING_OPEN if ours else Elsewhere.AUTHOR
    if _given_to_others(handlers, me):
        return Elsewhere.TEAMMATE
    reason = Reason.CAME_BACK if _same(last.who, author) else Reason.QUESTION
    return _item(repo, issue, reason, last.at, last.who, is_pr=False, me=me)


def in_order(items: Iterable[Waiting]) -> list[Waiting]:
    """By reason, then newcomers first, then the longest wait."""
    return sorted(items, key=lambda i: (ORDER.index(i.reason), not i.newcomer, i.since, i.repo, i.number))
