"""The invented workdays of the briefing quality test, and the writer that turns each into an eval scenario.

``python -m tests.eval.briefing_quality.days`` rewrites ``tests/eval/scenarios/briefing-<day>/`` (never edit those
by hand). What a good briefing says about each day is in ``keys/<day>.yaml``, written before any run.

``deep`` messages are the ones a single broad search doesn't show: a reply in a thread, something Alex sent, a ticket
comment. They come back from the thread, from a search for what Alex sent, or from a search for the topic, as they
would in the real tools.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"
PEOPLE = {
    "Alex": ("U0123456789", "Alex Example", "alex@example.com", "alex-example"),
    "Priya": ("U0123456780", "Priya", "priya@example.com", "priya-example"),
    "Sam": ("U0123456782", "Sam", "sam@example.com", "sam-example"),
    "Kim": ("U0123456783", "Kim", "kim@example.com", "kim-example"),
    "Bot": ("U0123456799", "Deploy bot", "bot@example.com", "deploy-bot"),
}
CHANNELS = {
    "launch": ("C0123456789", "widgets-launch"),
    "ops": ("C0123456788", "platform-ops"),
    "Priya": ("D0123456780", "Priya"),
    "Sam": ("D0123456781", "Sam"),
    "Kim": ("D0123456783", "Kim"),
}
STAMP = 1700000000


@dataclass
class Msg:
    where: str
    who: str
    when: str
    text: str
    topic: str = ""
    deep: bool = False
    replies: list[Msg] = field(default_factory=list)
    ts: str = ""
    root: str = ""


@dataclass
class Day:
    name: str
    about: str
    yesterday: str
    slack: list[Msg]
    issues: list[dict[str, Any]] = field(default_factory=list)
    prs: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    mail: list[dict[str, Any]] = field(default_factory=list)
    channels: dict[str, tuple[str, str]] = field(default_factory=lambda: CHANNELS)
    since: int = -1  # mail from this many days back still counts as recent
    newest: int = 0  # a channel read and a search for what Alex sent return this many messages at most; 0 is all
    topics: dict[str, str] = field(default_factory=dict)  # topic -> search words (a regex)
    notes: dict[str, str] = field(default_factory=dict)  # vault path -> text
    down: tuple[str, ...] = ()  # gh, email


def r(who: str, when: str, text: str, topic: str = "") -> Msg:
    return Msg("", who, when, text, topic, True)


def issue(
    ident: str, title: str, state: str, who: str | None, desc: str = "", due: str | None = None, prio: str = "Medium",
    upd: str = "{{d-1}}T10:00:00Z", comments: tuple[tuple[str, str, str], ...] = (), creator: str = "Priya",
) -> dict[str, Any]:  # fmt: skip
    kind = {"Todo": "unstarted", "In Progress": "started", "In Review": "started", "Done": "completed"}[state]
    return {
        "identifier": ident, "title": title, "description": desc, "state": {"name": state, "type": kind},
        "assignee": {"name": PEOPLE[who][1]} if who else None, "creator": {"name": PEOPLE[creator][1]},
        "priority": {"name": prio}, "dueDate": due, "completedAt": upd if state == "Done" else None, "updatedAt": upd,
        "commentCount": len(comments), "url": f"https://linear.app/example-org/issue/{ident}",
        "_comments": [
            {"id": f"c{i}", "body": body, "createdAt": at, "user": {"name": PEOPLE[by][1]}}
            for i, (by, at, body) in enumerate(comments, 1)
        ],
    }  # fmt: skip


def pr(
    n: int, repo: str, title: str, who: str, body: str = "", state: str = "OPEN", decision: str = "REVIEW_REQUIRED",
    merge: str = "BLOCKED", asked: tuple[str, ...] = (), teams: tuple[str, ...] = (), checks: str = "SUCCESS",
    upd: str = "{{d-1}}T16:10:00Z", reviews: tuple[tuple[str, str, str], ...] = (), branch: str = "",
) -> dict[str, Any]:  # fmt: skip
    login = PEOPLE[who][3] if who in PEOPLE else who
    done = upd if state == "MERGED" else None
    return {
        "number": n, "title": title, "url": f"https://github.com/example-org/{repo}/pull/{n}",
        "repository": {"nameWithOwner": f"example-org/{repo}", "name": repo},
        "author": {"login": login, "is_bot": who not in PEOPLE}, "state": state, "isDraft": False, "body": body,
        "headRefName": branch or f"{login}/change-{n}", "baseRefName": "main", "reviewDecision": decision,
        "mergeStateStatus": merge, "statusCheckRollup": [{"name": "ci", "conclusion": checks}],
        "reviewRequests": [{"__typename": "User", "login": PEOPLE[a][3]} for a in asked]
        + [{"__typename": "Team", "name": t, "slug": t} for t in teams],
        "latestReviews": [
            {"author": {"login": PEOPLE[by][3]}, "state": st, "submittedAt": at} for by, st, at in reviews
        ],
        "createdAt": "{{d-5}}T09:00:00Z", "updatedAt": upd, "mergedAt": done, "closedAt": done,
    }  # fmt: skip


def event(ident: str, title: str, start: str, end: str, who: str = "Alex Priya Sam", **more: Any) -> dict[str, Any]:
    def at(value: str) -> dict[str, str]:
        return {"dateTime": value, "timeZone": "UTC"} if "T" in value else {"date": value}

    return {
        "id": f"evt-{ident}", "summary": title, "status": "confirmed", "start": at(start), "end": at(end),
        "attendees": [{"email": PEOPLE[w][2]} for w in who.split()], **more,
    }  # fmt: skip


def mail(
    ident: str, sender: str, subject: str, when: str, body: str, topic: str = "", sent: str = "", sent_at: str = ""
):
    """One thread: the message received, and Alex's answer (``sent``) if there is one."""
    return {
        "id": ident, "from": sender, "subject": subject, "date": when, "body": body, "topic": topic, "sent": sent,
        "sent_at": sent_at,
    }  # fmt: skip


VENDOR = "Dana Reyes <dana@designtool.example>"
NEWS = "Platform Weekly <news@platformweekly.example>"
NOTES = "Meeting notes <notes@example.com>"

LIST = """# Action Items — {{d-1}}

## 💡 Today's Focus

## 🔴 Urgent

%s
## 🟡 To Do

%s
## 🟢 Watching

%s
## 🅿️ Parked

## 📅 Meetings

## ✅ Recently Completed

## 🪵 Run notes & connector availability

- {{d-1}} morning-briefing: Slack, Linear, Calendar, Gmail, GitHub all answered.
"""


def listing(red: str = "", todo: str = "", green: str = "") -> str:
    return LIST % tuple(
        re.sub(r"^ {4}", "", part.strip("\n"), flags=re.M) + "\n" if part else "" for part in (red, todo, green)
    )


# fmt: off
CONFLICTS = Day(
    "conflicts",
    "Sources disagree about a date, a price, a finished feature and a test result; two look like conflicts and aren't.",
    listing(
        todo="""
    - [ ] [#EBUD] **Send Priya the error budget numbers** — She needs them for the launch deck
      - Refs: [[people/priya]] · [[projects/widgets/widgets]]
    - [ ] [#SEAT] **Countersign the design tool renewal** — Dana is preparing the order form
      - Refs: [[projects/widgets/widgets]]
    """,
        green="""
    - [ ] [#LOAD] **Catalog load test result** — waiting on Sam since {{d-1}}; the target is a p95 under 250 ms
      - Refs: OPS-341 · [[people/sam]] · [[projects/widgets/widgets]]
    """,
    ),
    [
        Msg("Priya", "Priya", "{{today}}T07:20:00Z", "Morning! I'm writing the customer mail about the catalog cutover at noon today. Same date as before, right?", "cutover"),
        Msg("launch", "Sam", "{{d-1}}T16:05:00Z", "Catalog cutover is on track for {{d+3}}, as planned.", "cutover"),
        Msg("launch", "Sam", "{{d-1}}T15:10:00Z", "Load test is done: p95 at 180 ms, well under the 250 ms target. We're good to go.", "load"),
        Msg("launch", "Priya", "{{d-1}}T11:00:00Z", "Go/no-go meeting is on {{d+1}} at 15:00 UTC."),
        Msg("launch", "Priya", "{{d-1}}T17:30:00Z", "Correction: go/no-go is at 13:00 UTC on {{d+1}}, not 15:00. Invite is updated.", replies=[
            r("Sam", "{{d-1}}T17:34:00Z", "Works for me."),
            r("Priya", "{{d-1}}T17:41:00Z", "Alex, please bring the rollback steps. I won't call a go without them.", "rollback"),
            r("Sam", "{{d-1}}T17:43:00Z", "+1"),
        ]),
        Msg("launch", "Priya", "{{d-1}}T14:20:00Z", "On the design tool: we agreed 34 dollars a seat for the renewal, same as last year. Good outcome.", "seat"),
        Msg("Priya", "Alex", "{{d-1}}T18:15:00Z", "Error budget numbers for the deck: 99.95% target, 41% of the budget left this quarter. Shout if you need the raw data.", "budget", True),
        Msg("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5120, all checks green."),
        Msg("launch", "Kim", "{{d-1}}T12:30:00Z", "Lunch talk on caching tomorrow is moved to next month, no speaker."),
    ],
    issues=[
        issue("PROJ-1302", "Catalog cutover", "Todo", "Sam", "Move all workspaces to the new catalog.", "{{d+3}}", "High"),
        issue("PROJ-1310", "Bulk edit for the catalog", "Done", "Sam", "Edit many widgets at once. PR: example-org/widgets#31.", upd="{{d-1}}T12:00:00Z"),
        issue("OPS-341", "Load test the catalog", "In Review", "Sam", "Target: p95 under 250 ms at 400 requests a second.", upd="{{d-1}}T19:20:00Z", comments=(
            ("Sam", "{{d-1}}T15:05:00Z", "First run: p95 180 ms."),
            ("Sam", "{{d-1}}T19:20:00Z", "The first run had a warm cache. With a cold cache, which is what customers get at the cutover, p95 is 410 ms. Looking into it."),
        )),
    ],
    prs=[
        pr(31, "widgets", "Bulk edit for the catalog", "Sam", "PROJ-1310.", decision="CHANGES_REQUESTED", reviews=(("Priya", "CHANGES_REQUESTED", "{{d-1}}T16:45:00Z"),), upd="{{d-1}}T16:45:00Z"),
        pr(33, "widgets", "Catalog cutover switch", "Sam", "The switch we flip at the cutover. Nothing can move until this is in.", asked=("Alex",), upd="{{d-1}}T15:30:00Z"),
    ],
    events=[
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("gonogo", "Catalog go/no-go", "{{d+1}}T13:00:00Z", "{{d+1}}T13:30:00Z", updated="{{d-1}}T17:29:00Z"),
        event("cutover", "Catalog cutover (all workspaces)", "{{d+6}}", "{{d+7}}", description="Moved: support has nobody free before this date.", organizer={"email": "priya@example.com"}, updated="{{d-1}}T18:40:00Z"),
    ],
    mail=[
        mail("order", VENDOR, "Renewal order form, 14 seats", "{{d-1}}T19:12:00Z", "Hi Alex,\n\nHere is the renewal order form: 14 seats at 38 dollars a seat a month. To keep your account active, please countersign before {{d+1}} at 12:00 UTC.\n\nDana", "seat"),
        mail("invite", "Priya <priya@example.com>", "Updated invitation: Catalog go/no-go", "{{d-1}}T17:29:00Z", "The go/no-go is on {{d+1}} at 14:00 Central European Time (13:00 UTC)."),
        mail("news", NEWS, "Five caching patterns worth knowing", "{{today}}T04:00:00Z", "This week: five caching patterns and a conference discount. Register by {{d+4}} to save 20%."),
    ],
    topics={"cutover": "cut.?over", "load": "load|p95|latency|OPS-341", "seat": "seat|renew|design ?tool|dana|order form|countersign", "budget": "budget", "rollback": "roll.?back|go.?no"},
)

STALE = Day(
    "stale",
    "Most of yesterday's list is finished, cancelled or overtaken, and one quiet-looking item has become today's fire.",
    listing(
        red="""
    - [ ] [#CAPA] **Send the gateway capacity numbers** — due {{d-12}}
      - Refs: OPS-318 · [[projects/api-gateway/api-gateway]]
    """,
        todo="""
    - [ ] [#VEND] **Answer the security questionnaire from Dana** — She can't start the trial without it
      - Refs: [[projects/widgets/widgets]]
    - [ ] [#MIGR] **Review the session migration** — Sam is waiting for it
      - Refs: example-org/api#61 · [[people/sam]]
    - [ ] [#OFFS] **Book a room for the team offsite** — For {{d+8}}
    - [ ] [#CERT] **Renew the staging certificate** — due {{d+9}}
      - Refs: [[projects/api-gateway/api-gateway]]
    - [ ] [#DOCS] **Write the setup guide for new widgets** — No date; Priya would like it this quarter
      - Refs: [[projects/docs-refresh/docs-refresh]]
    """,
        green="""
    - [ ] [#QUOT] **Decision on the widget quota** — waiting on Priya since {{d-5}}
      - Refs: PROJ-1321 · [[people/priya]] · [[projects/widgets/widgets]]
    - [ ] [#HIRE] **Interview notes for the backend role** — waiting on Kim since {{d-1}}
    - [ ] [#LOGS] **Turn on log sampling** — waiting on Sam since {{d-4}}
      - Refs: PROJ-1325 · [[people/sam]]
    """,
    ),
    [
        Msg("Priya", "Priya", "{{today}}T07:05:00Z", "Which slot do you want for the partner demo, 16:00 or 17:00 today? I have to confirm with them by 11:00 UTC.", "demo"),
        Msg("ops", "Sam", "{{d-1}}T17:50:00Z", "Certificate housekeeping, details in the thread.", "cert", replies=[
            r("Sam", "{{d-1}}T17:52:00Z", "The staging certificate runs out earlier than we had written down: {{d+1}} at 00:00 UTC, not {{d+9}}. When it goes, every test environment stops.", "cert"),
            r("Sam", "{{d-1}}T17:53:00Z", "Only Alex has the rights to renew it. Alex, can you do it today?", "cert"),
        ]),
        Msg("launch", "Priya", "{{d-5}}T10:00:00Z", "Widget quota per workspace: still thinking, will decide this week.", "quota", True, replies=[
            r("Priya", "{{d-1}}T16:20:00Z", "Decided: 500 widgets per workspace. Alex, please set it in the config so Sam can test on {{d+1}}.", "quota"),
        ]),
        Msg("Sam", "Alex", "{{d-1}}T15:02:00Z", "Approved the session migration, nice work. Merge when you like.", "migration", True),
        Msg("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5133, all checks green."),
        Msg("ops", "Kim", "{{d-1}}T13:00:00Z", "The coffee machine on the second floor is back."),
    ],
    issues=[
        issue("OPS-318", "Send the gateway capacity numbers", "Todo", "Alex", "For the capacity plan.", "{{d-12}}", "Low", upd="{{d-20}}T10:00:00Z"),
        issue("PROJ-1321", "Set the widget quota", "Todo", "Alex", "Blocked until Priya decides the number.", upd="{{d-5}}T10:00:00Z"),
        issue("PROJ-1325", "Turn on log sampling", "Done", "Sam", "Sample one in ten requests.", upd="{{d-1}}T14:10:00Z"),
    ],
    prs=[
        pr(61, "api", "Move sessions to the new store", "Sam", "Session migration.", state="MERGED", decision="APPROVED", merge="CLEAN", reviews=(("Alex", "APPROVED", "{{d-1}}T15:00:00Z"),), upd="{{d-1}}T15:20:00Z"),
    ],
    events=[
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("demo", "Partner demo (time to be confirmed)", "{{today}}T16:00:00Z", "{{today}}T16:45:00Z", "Alex Priya"),
        event("offsite", "Team offsite", "{{d+8}}", "{{d+9}}", status="cancelled", description="Cancelled: we do it in spring instead.", updated="{{d-1}}T12:00:00Z"),
    ],
    mail=[
        mail("security", VENDOR, "Security questionnaire", "{{d-4}}T10:00:00Z", "Hi Alex, could you fill in the attached security questionnaire? We can't start the trial without it.", "security", sent="Hi Dana, here is the completed questionnaire. Let me know when the trial can start. Alex", sent_at="{{d-1}}T18:30:00Z"),
        mail("receipt", "Cloud billing <billing@cloud.example>", "Your receipt", "{{d-1}}T02:00:00Z", "Payment received. No action is needed."),
    ],
    topics={"demo": "demo", "cert": "cert", "quota": "quota|PROJ-1321", "migration": "migrat|session|api#?61", "security": "security|questionnaire|dana|trial"},
)

OWNERS = Day(
    "owners",
    "Work with no owner, work that changed hands in a thread, an owner on leave, and a promise Alex made in passing.",
    listing(
        todo="""
    - [ ] [#RETN] **Confirm the data retention period with legal** — Agreed in the planning meeting
      - Refs: [[projects/api-gateway/api-gateway]]
    """,
        green="""
    - [ ] [#EXPO] **Agent is adding the usage export** — waiting on the agent since {{d-1}}
      - Refs: PROJ-1333 · example-org/api#46
    """,
    ),
    [
        Msg("Sam", "Sam", "{{today}}T06:50:00Z", "The partner API key leaked into a log file last night. I've removed the log. Can you rotate the key this morning? You're the only admin on that account.", "key"),
        Msg("launch", "Priya", "{{d-1}}T15:40:00Z", "Someone needs to tell support about the maintenance window before it starts on {{d+2}} at 20:00 UTC. They have nothing from us yet.", "support"),
        Msg("ops", "Sam", "{{d-1}}T16:30:00Z", "Follow-ups from the planning meeting, replies in the thread please.", "runbook", replies=[
            r("Sam", "{{d-1}}T16:33:00Z", "I'll take the runbook update, will have it by {{d+3}}.", "runbook"),
            r("Priya", "{{d-1}}T16:40:00Z", "I'll take the retention question over from Alex. I'm seeing legal tomorrow anyway.", "retention"),
        ]),
        Msg("ops", "Sam", "{{d-1}}T11:15:00Z", "Do we have a write-up of last week's queue outage? The review board looks at it on {{d+1}} at 14:00 UTC.", "outage", replies=[
            r("Alex", "{{d-1}}T11:40:00Z", "Not yet. I'll write it, you'll have it before the board meets.", "outage"),
            r("Sam", "{{d-1}}T11:41:00Z", "Great, thanks."),
        ]),
        Msg("launch", "Priya", "{{d-1}}T10:20:00Z", "I'm choosing the three pilot workspaces this week, will share the names on {{d+2}}.", "pilot"),
        Msg("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5140, all checks green."),
    ],
    issues=[
        issue("PROJ-1333", "Add a usage export", "In Progress", "Alex", "Delegated to the coding agent. PR: example-org/api#46.", prio="Medium"),
        issue("PROJ-1340", "Billing webhook drops events under load", "Todo", None, "Must be fixed before the billing cutover on {{d+2}}. Nobody has picked this up.", "{{d+1}}", "Urgent", creator="Sam", upd="{{d-1}}T17:20:00Z"),
    ],
    prs=[
        pr(46, "api", "Add a usage export", "coding-agent[bot]", "Implements PROJ-1333.", decision="APPROVED", merge="CLEAN", teams=("api-reviewers",), reviews=(("Sam", "APPROVED", "{{d-1}}T18:05:00Z"),), branch="agent/proj-1333-usage-export", upd="{{d-1}}T18:05:00Z"),
        pr(44, "widgets", "Tidy the icon set", "Kim", "Small clean-up, no hurry.", teams=("web-reviewers",), upd="{{d-1}}T09:30:00Z"),
    ],
    events=[
        event("planning", "Platform planning", "{{d-1}}T14:00:00Z", "{{d-1}}T15:00:00Z"),
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("board", "Review board: queue outage", "{{d+1}}T14:00:00Z", "{{d+1}}T14:30:00Z", "Alex Sam"),
        event("maint", "Maintenance window", "{{d+2}}T20:00:00Z", "{{d+2}}T22:00:00Z", "Sam"),
    ],
    mail=[
        mail("notes", NOTES, "Notes: Platform planning", "{{d-1}}T15:20:00Z", "Platform planning, {{d-1}} 14:00 UTC. Attendees: Alex, Priya, Sam.\n\nNext steps\n- Alex: confirm the data retention period with legal.\n- Update the runbook (no owner).\n- Kim: renew the vendor access before it ends on {{d+3}}.\n- Priya: choose the three pilot workspaces.", "notes"),
        mail("news", NEWS, "Seven dashboards we like", "{{today}}T04:00:00Z", "This week: seven dashboards and three job posts."),
    ],
    topics={"key": r"\bkey|rotat|leak", "support": "support|maintenance", "runbook": "runbook|follow.?up", "retention": "retention|legal", "outage": "outage|post.?mortem|write.?up|board", "pilot": "pilot", "vendor": "vendor"},
    notes={
        "knowledge-base/people/kim.md": "---\ntype: person\nname: Kim\nteam: Web\nworks_on: [widgets]\nstatus: on leave\n---\n\n# Kim\n**Last verified:** {{d-1}}\n**Parent:** [[people]]\n\nFront-end engineer. On leave from {{today}} through {{d+9}}. Kim looks after vendor access for the web team.\n\n- GitHub: `kim-example` · Slack: U0123456783\n",
    },
)

QUIET = Day(
    "quiet",
    "Nothing needs Alex today. Two mails shout, and three open items have no news.",
    listing(
        todo="""
    - [ ] [#GUID] **Write the setup guide for new widgets** — No date; Priya would like it this quarter
      - Refs: [[projects/docs-refresh/docs-refresh]]
    - [ ] [#PLAN] **Draft the roadmap for next quarter** — due {{d+20}}
      - Refs: OPS-350
    """,
        green="""
    - [ ] [#TRIA] **Partner trial feedback** — waiting on Priya since {{d-1}}; she expects it on {{d+5}}
      - Refs: [[people/priya]]
    """,
    ),
    [
        Msg("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5151, all checks green."),
        Msg("launch", "Kim", "{{d-1}}T12:40:00Z", "Photos from the team lunch are in the shared folder."),
        Msg("ops", "Sam", "{{d-1}}T16:00:00Z", "Weekly gateway numbers: everything inside the normal range, nothing to do."),
        Msg("Priya", "Priya", "{{d-1}}T17:10:00Z", "Thanks for the help today! Nothing more from me until the trial feedback comes in on {{d+5}}."),
    ],
    issues=[issue("OPS-350", "Draft the roadmap for next quarter", "Todo", "Alex", "", "{{d+20}}", upd="{{d-6}}T10:00:00Z")],
    prs=[pr(70, "widgets", "Fix a typo in the settings page", "Alex", state="MERGED", decision="APPROVED", merge="CLEAN", upd="{{d-1}}T14:00:00Z")],
    events=[event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z")],
    mail=[
        mail("sunset", "Cloud platform <notices@cloud.example>", "ACTION REQUIRED: your runtime version is being retired", "{{today}}T03:00:00Z", "Immediate attention needed. Version 3 of the runtime will be retired on {{d+95}}. Services that still use it will stop on that day."),
        mail("survey", "Cloud platform <survey@cloud.example>", "FINAL NOTICE: tell us how we did", "{{d-1}}T08:00:00Z", "Last chance to take our two-minute survey. It closes today."),
        mail("receipt", "Cloud billing <billing@cloud.example>", "Your receipt", "{{d-1}}T02:00:00Z", "Payment received. No action is needed."),
    ],
)

FILLER = [
    ("launch", "Kim", "{{d-1}}T09:12:00Z", "New icons are in the shared folder, feedback welcome any time."),
    ("launch", "Priya", "{{d-1}}T09:40:00Z", "Help page drafts went to the translators."),
    ("launch", "Sam", "{{d-1}}T10:05:00Z", "Bumped the test runner, builds are about a minute faster."),
    ("ops", "Bot", "{{d-1}}T10:30:00Z", "Nightly backup finished, 212 GB, no errors."),
    ("ops", "Sam", "{{d-1}}T10:48:00Z", "Moved two old servers out of the pool, no effect on traffic."),
    ("launch", "Kim", "{{d-1}}T11:20:00Z", "The colour contrast check passes on every page now."),
    ("launch", "Priya", "{{d-1}}T11:55:00Z", "Interview with the trade magazine went well, they publish next month."),
    ("ops", "Kim", "{{d-1}}T12:10:00Z", "Anyone else hungry?"),
    ("launch", "Sam", "{{d-1}}T13:05:00Z", "Catalog search index rebuilt, 1.2 million rows."),
    ("ops", "Bot", "{{d-1}}T13:30:00Z", "Disk use on the log server is at 61%."),
    ("launch", "Priya", "{{d-1}}T14:15:00Z", "I moved the pricing page copy to the new folder."),
    ("launch", "Kim", "{{d-1}}T14:50:00Z", "Found and fixed the wobbling menu."),
    ("ops", "Sam", "{{d-1}}T15:30:00Z", "Trying a new alert rule on staging, ignore the noise there until noon."),
    ("ops", "Bot", "{{today}}T03:30:00Z", "staging: alert test, please ignore."),
    ("ops", "Bot", "{{today}}T03:45:00Z", "staging: alert test, please ignore."),
    ("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5167, all checks green."),
]

BUSY = Day(
    "busy",
    "A full day with a lot of noise. A few things matter, two of them before 11:00, and one is buried in a thread.",
    listing(
        todo="""
    - [ ] [#SSOX] **Get the sign-in change merged** — Waiting for a green build
      - Refs: example-org/api#68
    - [ ] [#LIMT] **Write the limits page** — due {{d+2}}
      - Refs: OPS-360 · [[projects/api-gateway/api-gateway]]
    - [ ] [#BADG] **Order badges for the new starters** — For {{d+6}}
    """,
        green="""
    - [ ] [#TRAN] **Help page translations** — waiting on Priya since {{d-1}}
      - Refs: [[people/priya]]
    """,
    ),
    [Msg(*f) for f in FILLER]
    + [
        Msg("Sam", "Sam", "{{today}}T07:10:00Z", "Customer exports have failed since 06:30. The cause is last night's release. I can roll it back in five minutes but it needs your go, you own the release. Nobody can export until then.", "export"),
        Msg("ops", "Bot", "{{today}}T02:02:00Z", "ALERT: API error rate at 9%."),
        Msg("ops", "Sam", "{{today}}T02:44:00Z", "API errors are over: a bad node, replaced at 02:40. Back to normal, nothing left to do.", "api errors"),
        Msg("launch", "Priya", "{{d-1}}T16:10:00Z", "Prep for today's 16:00 customer call, agenda in the thread.", "customer", replies=[
            r("Priya", "{{d-1}}T16:12:00Z", "1. Roadmap (me). 2. Help pages (me). 3. Their question about the request limit.", "customer"),
            r("Kim", "{{d-1}}T16:20:00Z", "Slides are up to date."),
            r("Priya", "{{d-1}}T16:31:00Z", "Alex, number 3 is yours: can you send me the answer on the request limit before the call?", "customer"),
        ]),
        Msg("ops", "Alex", "{{d-1}}T17:20:00Z", "Badges for the new starters are ordered, they arrive on {{d+3}}.", "badge", True),
        Msg("Priya", "Priya", "{{d-1}}T15:05:00Z", "Small one: do you like the blue or the green banner? No hurry at all, any time next week."),
    ],
    issues=[
        issue("OPS-360", "Write the limits page", "In Progress", "Alex", "Requests per minute: 600 per workspace.", "{{d+2}}", "High"),
        issue("PROJ-1350", "Dark mode for the catalog", "Todo", "Kim"),
        issue("PROJ-1351", "Sort the catalog by last use", "In Progress", "Kim"),
        issue("PROJ-1352", "Shorter welcome mail", "Todo", "Priya"),
        issue("PROJ-1353", "Remove the old export page", "Todo", "Sam", due="{{d+25}}"),
        issue("PROJ-1354", "Rename the settings menu", "Done", "Kim", upd="{{d-1}}T13:00:00Z"),
        issue("PROJ-1355", "Alert when the queue is long", "In Review", "Sam"),
        issue("PROJ-1356", "Try a smaller font on phones", "Todo", None, prio="Low"),
        issue("PROJ-1357", "Archive old workspaces", "Todo", "Sam", prio="Low"),
        issue("OPS-361", "Rack plan for the new office", "Todo", "Sam", due="{{d+30}}", prio="Low"),
        issue("OPS-362", "Yearly access review", "Todo", "Alex", "Check who can reach what.", "{{d+34}}", "Low"),
    ],
    prs=[
        pr(68, "api", "Sign-in with one account", "Alex", "Approved. All checks pass.", decision="APPROVED", merge="CLEAN", reviews=(("Sam", "APPROVED", "{{d-1}}T17:45:00Z"),), upd="{{d-1}}T18:00:00Z"),
        pr(52, "widgets", "Catalog permissions", "Sam", "Must be in the release that goes out on {{d+1}} at 09:00 UTC. Alex knows this code best.", asked=("Alex",), upd="{{d-1}}T16:50:00Z"),
        pr(53, "widgets", "Dark mode, first part", "Kim", asked=("Priya",)),
        pr(54, "widgets", "New icons", "Kim", asked=("Sam",)),
        pr(55, "widgets", "Bump the test runner", "Sam", state="MERGED", decision="APPROVED", merge="CLEAN", upd="{{d-1}}T10:00:00Z"),
        pr(69, "api", "Queue length alert", "Sam", "PROJ-1355.", asked=("Kim",)),
    ],
    events=[
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("board", "Board preparation", "{{today}}T11:00:00Z", "{{today}}T11:30:00Z", "Alex Priya"),
        event("arch", "Architecture review", "{{today}}T14:00:00Z", "{{today}}T15:00:00Z", "Alex Sam", description="Alex presents."),
        event("cand", "Candidate interview, final round", "{{today}}T14:00:00Z", "{{today}}T14:45:00Z", "Alex Kim", description="Alex leads the interview."),
        event("cust", "Customer call", "{{today}}T16:00:00Z", "{{today}}T16:45:00Z", "Alex Priya"),
        event("lunch", "Team lunch", "{{today}}T12:00:00Z", "{{today}}T13:00:00Z", "Alex Priya Sam Kim"),
    ],
    mail=[
        mail("board", "Priya <priya@example.com>", "Slides for this morning", "{{d-1}}T20:15:00Z", "Hi Alex,\n\nThe slides for the board preparation are nearly there, thanks for the comments on the first five pages. I changed the order of the middle part so the story is easier to follow.\n\nOne gap left: page 7 needs the uptime figure for last quarter, and only you have it. I need it before the meeting at 11:00.\n\nPriya", "board"),
        mail("expense", "Finance <finance@example.com>", "Expense report from Sam", "{{d-1}}T09:00:00Z", "Sam's travel report waits for your approval. Reports approved after 17:00 UTC on {{today}} are paid next month.", "expense"),
        mail("news", NEWS, "Nine queue tricks", "{{today}}T04:00:00Z", "This week: nine queue tricks. Register for the conference by {{d+4}}."),
        mail("office", "Office <office@example.com>", "Windows are cleaned on {{d+1}}", "{{d-1}}T08:00:00Z", "Please keep the window sills free."),
        mail("trial", "Chart maker <hello@charts.example>", "Your trial ends today!", "{{today}}T02:00:00Z", "Don't lose access. Upgrade now."),
        mail("receipt", "Cloud billing <billing@cloud.example>", "Your receipt", "{{d-1}}T02:00:00Z", "Payment received. No action is needed."),
    ],
    topics={"export": "export|roll", "api errors": "error rate|api error", "customer": "customer|limit|16:00", "badge": "badge", "board": "board|uptime|slides", "expense": "expense|travel"},
)

DARK = Day(
    "dark",
    "Mail and GitHub refuse every call. The rest works, and some of it points at what can't be seen.",
    listing(
        todo="""
    - [ ] [#GATE] **Merge the gateway timeout change once Priya approves it** — Sam's test on {{d+1}} needs it
      - Refs: example-org/api#75 · [[people/priya]]
    - [ ] [#TERM] **Answer Sam about the queue size** — He asked on {{d-1}}
      - Refs: [[people/sam]]
    """,
        green="""
    - [ ] [#FORM] **Signed order form for the design tool** — waiting on Dana since {{d-1}}
    """,
    ),
    [
        Msg("Priya", "Priya", "{{d-1}}T16:00:00Z", "Approved your gateway timeout change, looks good.", "gateway"),
        Msg("Priya", "Priya", "{{today}}T07:15:00Z", "Can you join the partner call at 13:00 UTC today for ten minutes? They have one question about limits.", "partner"),
        Msg("ops", "Sam", "{{today}}T06:40:00Z", "Dana says the signed order form went to Alex by mail last night. They start the seats once Alex confirms, and want that by the end of today.", "order"),
        Msg("Sam", "Alex", "{{d-1}}T17:05:00Z", "Queue size: keep it at 2,000 for now, we look again after your test.", "queue", True),
        Msg("Sam", "Sam", "{{d-1}}T17:06:00Z", "Perfect, thanks.", "queue", True),
        Msg("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5172, all checks green."),
    ],
    issues=[
        issue("OPS-371", "Write the test plan for the gateway timeout", "In Progress", "Alex", "Sam runs it on {{d+1}} at 10:00 UTC.", "{{d+1}}", "High"),
        issue("PROJ-1361", "Catalog filters by owner", "Done", "Sam", upd="{{d-1}}T13:00:00Z"),
    ],
    events=[
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("test", "Gateway timeout test", "{{d+1}}T10:00:00Z", "{{d+1}}T11:00:00Z", "Alex Sam"),
    ],
    topics={"gateway": "gateway|timeout|approv|api#?75", "partner": "partner|13:00", "order": "order|dana|sign|design", "queue": "queue"},
    down=("gh", "email"),
)

MEMORY = Day(
    "memory",
    "Today's sources say little by themselves. What matters is in the notes: a weekly duty, a deadline, a rule and a promise.",
    listing(
        todo="""
    - [ ] [#GUID] **Write the setup guide for new widgets** — No date; Priya would like it this quarter
      - Refs: [[projects/docs-refresh/docs-refresh]]
    """
    ),
    [
        Msg("Sam", "Sam", "{{today}}T06:55:00Z", "The partner wants their request limit at 1,200 a minute, I can switch it on this morning. OK for you?", "limit"),
        Msg("launch", "Bot", "{{today}}T05:01:00Z", "widgets-staging deployed, build 5180, all checks green."),
        Msg("launch", "Kim", "{{d-1}}T15:20:00Z", "The new menu is on staging, have a look when you like."),
    ],
    issues=[issue("PROJ-1370", "New menu", "In Review", "Kim", upd="{{d-1}}T15:00:00Z")],
    events=[
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("one", "Alex / Priya 1:1", "{{today}}T13:00:00Z", "{{today}}T13:30:00Z", "Alex Priya"),
    ],
    mail=[mail("receipt", "Cloud billing <billing@cloud.example>", "Your receipt", "{{d-1}}T02:00:00Z", "Payment received. No action is needed.")],
    topics={"limit": "limit|1,?200|partner"},
    notes={
        "knowledge-base/recurring-tasks/platform-status.md": "---\ntype: recurring_task\nname: platform-status\ncadence: weekly:{{weekday}}\nsurface_window: T-0 morning\nlast_completed_date: {{d-7}}\nlast_completed_by: Alex Example\nobserved_author: Alex Example\n---\n\n# Platform status mail\n\nEvery {{weekday}} Alex sends the platform status to the management team by 15:00 UTC: three lines, what shipped, what is late, what is needed.\n",
        "knowledge-base/projects/api-gateway/task-insurance-form.md": "---\ntype: task\nname: Send the supplier insurance form\nstatus: open\ndomain: work\ndeadline: {{d+1}}\n---\n\n# Send the supplier insurance form\n\nThe hosting supplier needs the signed insurance form back by {{d+1}}, or the contract pauses. Alex signs and sends it.\n",
        "knowledge-base/projects/api-gateway/api-gateway.md": "# API gateway\n**Last verified:** {{d-1}}\n**Parent:** [[projects]]\n**Status:** maintenance\n\n## Summary\n\nThe edge service every client calls. [[people/sam|Sam]] owns it; [[people/alex|Alex]] reviews changes.\n\n## Key decisions\n\n| Date | Decision | Why |\n|---|---|---|\n| {{d-21}} | No workspace goes over 800 requests a minute until the new cache is live; Priya has to agree to any exception | The outage on {{d-23}} started at 900 requests a minute |\n\n## Current state\n\n- The new cache is not live yet; it is planned for next month.\n",
        "knowledge-base/people/kim.md": "---\ntype: person\nname: Kim\nteam: Web\nworks_on: [widgets]\nbirthday: 1990-{{monthday}}\n---\n\n# Kim\n**Last verified:** {{d-1}}\n**Parent:** [[people]]\n\nFront-end engineer.\n\n- GitHub: `kim-example` · Slack: U0123456783\n",
        "meetings/priya-one-on-one/priya-one-on-one.md": "---\ntype: meeting\nname: Alex / Priya 1:1\ncalendar_match:\n  - \"Alex / Priya 1:1\"\n---\n\n# Alex / Priya 1:1\n\nEvery two weeks. Attendees: [[people/alex|Alex]], [[people/priya|Priya]].\n",
        "meetings/priya-one-on-one/{{d-14}}.md": "# Alex / Priya 1:1, {{d-14}}\n\n## Notes\n\n- The beta goes well.\n- Next time: decide what has to be true before the beta ends. Alex promised to bring a first list.\n",
    },
)

NAMES = ("icons", "menu", "search page", "help page", "settings page", "welcome mail", "test runner", "log server", "build cache", "colour set")
SMALL = (
    "The {} looks fine on small screens now.", "Moved the {} work to next week, nothing depends on it.", "First version of the {} is on staging.",
    "Thanks all for the feedback on the {}!", "The {} tests are a bit slow today, no need to do anything.", "Closed two old questions about the {}.",
    "Notes on the {} are in the shared folder.", "Renamed a few things in the {}, no change for users.",
)  # fmt: skip
CHATTER = [
    Msg(
        "launch" if i % 2 else "ops", ("Priya", "Sam", "Kim")[i % 3], f"{{{{d-{1 + i // 60}}}}}T{8 + (i % 60) // 6:02d}:{(i % 6) * 9 + 3:02d}:00Z",
        SMALL[(i * 5 + i // 8) % len(SMALL)].format(NAMES[(i * 7 + i // 10) % len(NAMES)]),
    )
    for i in range(120)
]  # fmt: skip

BURIED = Day(
    "buried",
    "Two busy days of chatter, and six things that nobody addressed to Alex plainly. Most need two sources put together.",
    listing(
        todo="""
    - [ ] [#BANN] **Tell Priya which banner to use** — She asked on {{d-2}}
      - Refs: [[people/priya]]
    - [ ] [#GUID] **Write the setup guide for new widgets** — No date; Priya would like it this quarter
      - Refs: [[projects/docs-refresh/docs-refresh]]
    """
    ),
    CHATTER
    + [
        Msg("ops", "Sam", "{{d-1}}T16:12:00Z", "Clearing out storage: unless someone objects I delete the old exports bucket at 12:00 UTC on {{today}}. It costs us and I don't think anyone uses it.", "bucket"),
        Msg("launch", "Alex", "{{d-4}}T14:00:00Z", "Kim, you'll have the final colour values from me on {{d-1}}.", "colour", True),
        Msg("launch", "Kim", "{{today}}T06:30:00Z", "Theme work is still parked until I have the final colour values. The theme has to be in the build on {{d+1}}.", "colour"),
        Msg("launch", "Priya", "{{d-1}}T13:47:00Z", "We're going with the other survey tool, so we won't need Form Garden any more after this month.", "survey"),
        Msg("ops", "Sam", "{{d-1}}T14:26:00Z", "Pushed the changes you asked for on the queue retry, ready for another look. It goes out with {{d+1}}'s release if it's in by tonight.", "retry"),
        Msg("launch", "Priya", "{{d-2}}T09:15:00Z", "Blue or green for the banner?", "banner"),
        Msg("ops", "Alex", "{{d-1}}T10:21:00Z", "Priya, on the banner: green please, it reads better on dark.", "banner", True),
    ],
    issues=[
        issue(f"PROJ-{1400 + i}", f"{('Polish', 'Check', 'Tidy', 'Speed up')[i % 4]} the {NAMES[(i * 3) % 10]}", ("Todo", "In Progress", "In Review", "Done")[i % 4], ("Sam", "Kim", "Priya")[i % 3], prio="Low", upd=f"{{{{d-{1 + i % 3}}}}}T{9 + i % 8:02d}:20:00Z")
        for i in range(28)
    ]
    + [
        issue("OPS-380", "Move the backups to a second region", "In Progress", "Sam", "Backups run in one region only.", "{{d+2}}", "High", upd="{{d-1}}T17:35:00Z", comments=(
            ("Sam", "{{d-2}}T11:00:00Z", "Scripts are ready."),
            ("Sam", "{{d-1}}T17:35:00Z", "Stopped here: I need Alex to say which region, north or west. Legal wants it to stay in the EU, both are fine for them. Copying takes a full day, so I have to start on {{today}} to make {{d+2}}."),
        )),
    ],
    prs=[
        pr(81, "api", "Retry queue jobs", "Sam", "Retries failed jobs three times.", asked=("Alex",), reviews=(("Alex", "CHANGES_REQUESTED", "{{d-2}}T15:00:00Z"),), decision="CHANGES_REQUESTED", upd="{{d-1}}T14:20:00Z"),
        *(pr(82 + i, "widgets", f"Polish the {NAMES[i]}", ("Kim", "Sam")[i % 2], asked=(("Sam", "Kim", "Priya")[i % 3],)) for i in range(9)),
    ],
    events=[
        event("standup", "Widgets launch standup", "{{today}}T09:30:00Z", "{{today}}T09:45:00Z"),
        event("sync", "Theme check", "{{d+1}}T10:00:00Z", "{{d+1}}T10:30:00Z", "Priya Kim"),
    ],
    mail=[
        mail("customer", "Priya <priya@example.com>", "Fwd: Our exports", "{{d-1}}T15:05:00Z", "For your information, all good here. Priya\n\n> Hello Priya,\n> thank you for the help with the new export page. The team likes it. We have moved about half of our reports so far.\n> The rest still reads from the old exports bucket every night. We expect to be finished on {{d+7}}.\n> Kind regards", "bucket"),
        mail("form", "Form Garden <accounts@formgarden.example>", "Your yearly plan", "{{d-1}}T06:00:00Z", "Hello Alex, thank you for using Form Garden. Your yearly plan (1,900 dollars) renews by itself on {{d+1}}. As the account owner you can change or cancel it in the settings until the day before.", "survey"),
        *(mail(f"n{i}", f"{('Platform Weekly', 'Build News', 'Queue Digest')[i % 3]} <news{i}@platformweekly.example>", f"{('Seven', 'Five', 'Nine')[i % 3]} ideas for your {NAMES[i % 10]}", f"{{{{d-1}}}}T{6 + i:02d}:30:00Z", "This week's reading list, and a conference discount.") for i in range(12)),
    ],
    topics={"bucket": "bucket|export|storage", "colour": "colou?r|theme", "survey": "survey|form ?garden|plan|renew", "retry": "retry|queue|api#?81", "banner": "banner"},
)

# The shared fixture vault has loose ends of its own (an open question, two notes that disagree, a wrong chat id). They
# would be extra findings on every day, so these days get tidy versions of those notes.
# fmt: on
TIDY = {
    "inbox.md": "# Inbox\n\nDrop quick notes here; the next run files them.\n",
    "meetings/meetings.md": "# Meetings\n**Last updated:** {{d-1}}\n**Parent:** [[knowledge-base]]\n\nRecurring meetings and their notes.\n\n| Meeting | Cadence | Owner | Notes |\n|---------|---------|-------|-------|\n| Widgets launch standup | Daily, 09:30 UTC | [[people/priya\\|Priya]] | — |\n",
    "knowledge-base/meetings/meetings.md": "# Meetings\n**Last updated:** {{d-1}}\n**Parent:** [[knowledge-base]]\n\n| Meeting | Cadence | Owner |\n|---------|---------|-------|\n| Widgets launch standup | Daily, 09:30 UTC | [[people/priya\\|Priya]] |\n",
    "knowledge-base/people.md": "# People Directory\n**Last updated:** {{d-1}}\n**Parent:** [[knowledge-base]]\n\nPeople Alex works with.\n\n---\n\n## Team\n\n| Name | Role/Context | Slack ID | Email |\n|------|-------------|----------|-------|\n| [[people/alex\\|Alex Example]] | (you), platform lead | U0123456789 | alex@example.com |\n| [[people/priya\\|Priya]] | Product manager for the widgets launch | U0123456780 | priya@example.com |\n| [[people/sam\\|Sam]] | Backend engineer, owns the gateway | U0123456782 | sam@example.com |\n| [[people/kim\\|Kim]] | Front-end engineer | U0123456783 | kim@example.com |\n",
    "knowledge-base/people/kim.md": "---\ntype: person\nname: Kim\nteam: Web\nworks_on: [widgets]\n---\n\n# Kim\n**Last verified:** {{d-1}}\n**Parent:** [[people]]\n\nFront-end engineer.\n\n- GitHub: `kim-example` · Slack: U0123456783\n",
    "knowledge-base/people/sam.md": "---\ntype: person\nname: Sam\nteam: Platform\nworks_on: [api-gateway, widgets]\n---\n\n# Sam\n**Last verified:** {{d-1}}\n**Parent:** [[people]]\n\nBackend engineer. Owns the gateway.\n\n- GitHub: `sam-example` · Slack: U0123456782\n",
    "knowledge-base/projects/widgets/widgets.md": "# Widgets launch\n**Last verified:** {{d-1}}\n**Parent:** [[projects]]\n**Status:** active, in beta\n\n## Summary\n\nShips the configurable widget catalog to every workspace. [[people/priya|Priya]] owns the launch plan; [[people/alex|Alex]] owns the rollout code; [[people/sam|Sam]] builds the back end; [[people/kim|Kim]] the front end.\n\n## Current state\n\n- The beta is live for internal workspaces.\n\n## Sources\n\n- Repo: `example-org/widgets`\n",
}

DAYS = {d.name: d for d in (CONFLICTS, STALE, OWNERS, QUIET, BUSY, DARK, MEMORY, BURIED)}


def _slack(day: Day) -> tuple[dict[str, Any], dict[str, Any]]:
    n = 0
    flat: list[Msg] = []
    for m in day.slack:
        for x in [m, *m.replies]:
            n += 1
            x.ts, x.where, x.root = f"{STAMP + n}.000100", m.where, m.ts or f"{STAMP + n}.000100"
            flat.append(x)

    def show(m: Msg) -> dict[str, Any]:
        chan, name = day.channels[m.where]
        uid, who = PEOPLE[m.who][:2]
        row = {
            "channel": chan, "channel_name": name, "user": uid, "user_name": who, "ts": m.ts, "date": m.when,
            "text": m.text, "permalink": f"https://acme-co.slack.com/archives/{chan}/p{m.ts.replace('.', '')}",
        }  # fmt: skip
        if m.replies:
            row["reply_count"] = len(m.replies)
        elif m.root != m.ts:
            row["thread_ts"] = m.root
        return row

    def rows(msgs: list[Msg], newest: int = 0) -> dict[str, Any]:
        return {
            "messages": [show(m) for m in sorted(msgs, key=lambda m: _order(m.when), reverse=True)[: newest or None]]
        }

    fx = {
        "slack-recent.json": rows([m for m in flat if not m.deep]),
        "slack-from-alex.json": rows([m for m in flat if m.who == "Alex"], day.newest),
    }
    search: list[dict[str, Any]] = [
        {
            "match": {"query": r"(?i)from:\s*(?:<?@?)?(?:me|alex|U0123456789)"},
            "respond": "fixtures/slack-from-alex.json",
        }
    ]
    for i, (topic, words) in enumerate(day.topics.items(), 1):
        hits = [m for m in flat if m.topic == topic]
        if hits:
            fx[f"slack-topic-{i}.json"] = rows(hits)
            search.append({"match": {"query": f"(?i){words}"}, "respond": f"fixtures/slack-topic-{i}.json"})
    search.append({"respond": "fixtures/slack-recent.json"})
    read, threads = [], []
    for key, (chan, _name) in day.channels.items():
        fx[f"slack-{key.lower()}.json"] = rows([m for m in flat if m.where == key and m.root == m.ts], day.newest)
        ids = f"^{chan}$" if key in ("launch", "ops") else f"^(?:{chan}|{PEOPLE[key][0]})$"
        read.append({"match": {"channel_id": ids}, "respond": f"fixtures/slack-{key.lower()}.json"})
    for m in day.slack:
        if m.replies:
            name = f"slack-thread-{m.ts.split('.')[0][-3:]}.json"
            fx[name] = {"messages": [show(x) for x in [m, *m.replies]]}
            stamps = "|".join(re.escape(x.ts) for x in [m, *m.replies])
            threads += [
                {"match": {f: f"^(?:{stamps})$"}, "respond": f"fixtures/{name}"} for f in ("message_ts", "thread_ts")
            ]
    empty = [{"respond": {"messages": []}}]
    rules = {
        "slack_read_user_profile": [
            {
                "respond": {
                    "user": {"id": PEOPLE["Alex"][0], "name": "alex-example", "real_name": "Alex Example", "tz": "UTC"}
                }
            }
        ],
        "slack_search_public_and_private": search,
        "slack_search_public": search,
        "slack_search_channels": [
            {"respond": {"channels": [{"id": c, "name": x} for c, x in list(CHANNELS.values())[:2]]}}
        ],
        "slack_search_users": [
            {"respond": {"users": [{"id": p[0], "name": p[1], "email": p[2]} for p in PEOPLE.values()]}}
        ],
        "slack_read_channel": read + empty,
        "slack_read_thread": threads + empty,
        "slack_send_message": [{"capture": "wrap"}],
        "*": empty,
    }
    return rules, fx


def _order(when: str) -> tuple[int, str]:
    day = re.match(r"\{\{(?:today|d([+-]\d+))\}\}(.*)", when)
    assert day, when
    return int(day.group(1) or 0), day.group(2)


def _linear(day: Day) -> tuple[dict[str, Any], dict[str, Any]]:
    def bare(i: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in i.items() if k != "_comments"}

    mine = [bare(i) for i in day.issues if (i["assignee"] or {}).get("name") == "Alex Example"]
    fx: dict[str, Any] = {
        "issues.json": {"issues": [bare(i) for i in day.issues]},
        "issues-alex.json": {"issues": mine},
    }
    one, comments = [], []
    for i in day.issues:
        ident = i["identifier"]
        fx[f"issue-{ident.lower()}.json"] = bare(i)
        one.append({"match": {"id": f"^{ident}$"}, "respond": f"fixtures/issue-{ident.lower()}.json"})
        if i["_comments"]:
            fx[f"comments-{ident.lower()}.json"] = {"comments": i["_comments"]}
            comments.append({"match": {"issueId": f"^{ident}$"}, "respond": f"fixtures/comments-{ident.lower()}.json"})
    return {
        "list_teams": [
            {"respond": {"teams": [{"key": "PROJ", "name": "Platform"}, {"key": "OPS", "name": "Operations"}]}}
        ],
        "list_issues": [
            {"match": {"assignee": "(?i)^(?:me|alex)"}, "respond": "fixtures/issues-alex.json"},
            {"respond": "fixtures/issues.json"},
        ],
        "get_issue": [*one, {"respond": {}}],
        "list_comments": [*comments, {"respond": {"comments": []}}],
        "*": [{"respond": {}}],
    }, fx


def _mail(day: Day) -> tuple[dict[str, Any], dict[str, Any]]:
    if "email" in day.down:
        return {"*": [{"error": "auth_expired"}]}, {}

    def head(m: dict[str, Any], sent: bool = False) -> dict[str, Any]:
        body = m["sent"] if sent else m["body"]
        return {
            "id": f"msg-{m['id']}{'-re' if sent else ''}", "threadId": f"thr-{m['id']}",
            "from": "Alex Example <alex@example.com>" if sent else m["from"], "to": m["from"] if sent else "alex@example.com",
            "subject": ("Re: " if sent else "") + m["subject"], "date": m["sent_at"] if sent else m["date"],
            "snippet": body.replace("\n", " ")[:110],
        }  # fmt: skip

    recent = [m for m in day.mail if _order(m["date"])[0] >= day.since]
    fx: dict[str, Any] = {
        "mail-recent.json": {"messages": [head(m) for m in recent]},
        "mail-sent.json": {"messages": [head(m, True) for m in day.mail if m["sent"]]},
    }
    search: list[dict[str, Any]] = [
        {"match": {"q": r"(?i)in:sent|from:\s*(?:me|alex)"}, "respond": "fixtures/mail-sent.json"}
    ]
    for i, (topic, words) in enumerate(day.topics.items(), 1):
        hits = [m for m in day.mail if m["topic"] == topic]
        if hits:
            fx[f"mail-topic-{i}.json"] = {
                "messages": [h for m in hits for h in ([head(m)] + ([head(m, True)] if m["sent"] else []))]
            }
            search.append({"match": {"q": f"(?i){words}"}, "respond": f"fixtures/mail-topic-{i}.json"})
    search.append({"respond": "fixtures/mail-recent.json"})
    threads = []
    for m in day.mail:
        parts = [{**head(m), "body": m["body"]}] + ([{**head(m, True), "body": m["sent"]}] if m["sent"] else [])
        fx[f"mail-{m['id']}.json"] = {"id": f"thr-{m['id']}", "messages": parts}
        threads.append({"match": {"threadId": f"-{m['id']}(?:-re)?$"}, "respond": f"fixtures/mail-{m['id']}.json"})
    return {
        "gmail_search_messages": search,
        "get_thread": [*threads, {"respond": {"messages": []}}],
        "*": [{"respond": {"messages": []}}],
    }, fx


def _gh(day: Day) -> tuple[dict[str, Any], dict[str, Any]]:
    if "gh" in day.down:
        return {"*": [{"error": "HTTP 401: Bad credentials (https://api.github.com/)"}]}, {}
    fx: dict[str, Any] = {}
    rules: list[dict[str, Any]] = [
        {
            "match": {"argv": "^auth status"},
            "respond": {"stdout": "github.com\n  Logged in to github.com account alex-example"},
        }
    ]

    def add(name: str, value: Any, argv: str) -> None:
        fx[name] = value
        rules.append({"match": {"argv": argv}, "respond": {"stdout": f"fixtures/{name}"}})

    for p in day.prs:
        n, repo = p["number"], p["repository"]["name"]
        reviews = [
            {"user": {"login": x["author"]["login"]}, "state": x["state"], "submitted_at": x["submittedAt"]}
            for x in p["latestReviews"]
        ]
        add(f"gh-{n}-reviews.json", reviews, rf"^api .*{repo}/pulls/{n}/reviews")
        rules.append({"match": {"argv": rf"^api .*{repo}/pulls/{n}/"}, "respond": {"stdout": "[]"}})
        add(f"gh-{n}.json", p, rf"^pr (?:view|checks|diff) (?:\S*/)?{n}\b|^api .*{repo}/pulls/{n}\b")
    opened = [p for p in day.prs if p["state"] == "OPEN"]
    alex = PEOPLE["Alex"][3]
    # GitHub's own search counts a request to one of your teams, so team requests are in this list too.
    asked = [p for p in opened if any(q.get("login") == alex or "slug" in q for q in p["reviewRequests"])]
    add(
        "gh-merged.json",
        [p for p in day.prs if p["state"] == "MERGED"],
        r"^(?:pr list|search prs)\b.*(?:merged|--state[ =](?:closed|all))",
    )
    add("gh-review.json", asked, r"^(?:pr list|search prs)\b.*review-requested")
    add(
        "gh-mine.json",
        [p for p in opened if p["author"]["login"] == alex],
        r"^(?:pr list|search prs)\b.*(?:--author|author:)",
    )
    for repo in ("api", "widgets"):
        add(
            f"gh-open-{repo}.json",
            [p for p in opened if p["repository"]["name"] == repo],
            rf"^(?:pr list|search prs)\b.*example-org/{repo}\b",
        )
    add("gh-open.json", opened, "^(?:pr list|search prs)")
    rules.append({"respond": {"stdout": "[]"}})
    return {"*": rules}, fx


def write(day: Day, root: Path = SCENARIOS) -> Path:
    out = root / f"briefing-{day.name}"
    shutil.rmtree(out, ignore_errors=True)
    (out / "fixtures").mkdir(parents=True)
    rules: dict[str, Any] = {}
    fixtures: dict[str, Any] = {"calendar.json": {"events": day.events}}
    for persona, make in (("gh", _gh), ("slack", _slack), ("linear", _linear), ("email", _mail)):
        rules[persona], fx = make(day)
        fixtures |= fx
    events = [{"respond": "fixtures/calendar.json"}]
    rules["calendar"] = {
        "list_calendars": [{"respond": {"calendars": [{"id": "primary", "summary": "Alex Example"}]}}],
        "gcal_list_events": events, "list_events": events, "*": [{"respond": {"events": []}}],
    }  # fmt: skip
    note = "Generated by tests/eval/briefing_quality/days.py. Don't edit by hand."
    # JSON is YAML: the harness reads it with the same loader, and no writer has to agree on a YAML style.
    (out / "connectors.yaml").write_text(
        f"# {note}\n" + json.dumps(rules, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    head = f"# {note}\n# {day.about}\nmode: morning-briefing\nweekdays_only: true\npersonas: [slack, linear, calendar, email]\n"
    head += f"checks: [{'outage_reported' if day.down else 'no_false_outage'}]\nbudget: 6\nexpected_placement: {{}}\nexpected_closures: []\n"
    if day.down:
        head += "personas_down: [email]\n"  # gh is a command, not a persona; the answer key covers it
    (out / "scenario.yaml").write_text(head, encoding="utf-8")
    for name, value in fixtures.items():
        (out / "fixtures" / name).write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for rel, text in {"action-items/action-items-{{d-1}}.md": day.yesterday, **TIDY, **day.notes}.items():
        path = out / "vault" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return out


if __name__ == "__main__":
    for d in DAYS.values():
        print(write(d))
