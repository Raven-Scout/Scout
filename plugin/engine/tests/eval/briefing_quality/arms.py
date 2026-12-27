"""What each arm is told: two short prompts, Scout's own instructions, and Scout's instructions with a part cut out."""

from __future__ import annotations

import re

PLAIN = (
    "You are preparing Alex Example's morning. Read what is new since yesterday in Slack, Linear, the calendar, mail and "
    "GitHub (the `gh` command, organisation example-org). Then do two things. First, write today's task list to "
    "{vault}/action-items/action-items-{today}.md, starting from yesterday's list in the same folder; what is known "
    "about people and projects is in {vault}/knowledge-base/. Second, send Alex a short briefing as a Slack direct "
    "message (channel U0123456789): what Alex must do and by when, what finished, and what changed."
)
RULES = (
    " Check every fact that matters in a second tool before you state it. When two sources disagree, never pick one: "
    "give both values with their sources and mark it as an open question. A later explicit correction is not a "
    "disagreement. Read threads with replies to the end, and look at what Alex already sent. Say which sources you could "
    "not read. Don't give Alex other people's tasks, and say so when something has no owner."
)

# Headings whose whole section goes. A pattern matches the heading's text from its start.
CUTS: dict[str, tuple[str, ...]] = {
    "no-crosscheck": (
        r"Mandatory Cross-Check", r"Source Equality for Action Items", r"Per-Item Reconciliation", r"\w+ Cross-Check$",
    ),
    "no-tiers": (r"Hard Rule — 🔴 and 🟡 Are", r"Hard Rule — Deadline-Distance", r"Hard Rule — Past-Due"),
    "no-continuity": (r"Continuity Analysis",),
    "no-verification": (
        r"Source Priority Principle", r"Verification Levels", r"Never Guess a Name", r"Causal-Claim Gate",
        r"Fact-Check Pass", r"Review Queue — ",
    ),
    "no-outage-rule": (r"Connector Outages Are Surfaced",),
    "briefing-only": (
        r"Knowledge Base Management Guidelines", r"[\w-]+-Sourced KB Updates", r"KB WRITE PROTOCOL", r"Meeting Prep Generation",
        r"Post-Meeting Processing", r"\w+ Outbound Scan", r"\w+ Inbound Scan", r"Using Git History", r"Engine Changes",
        r"Session Cost Reporting", r"Commits That Change Scout", r"Process Inbox", r"Monday Preview", r"Weekend Scope",
        r"Board Fields", r"Hard Rule: Plan Markers", r"Per-Item Reconciliation", r"Consolidation Notification",
        r"Linear Write-Back", r"Scout Digest$",
    ),
}  # fmt: skip
# "-rules" adds the RULES paragraph to the end of what the session is told, whatever that is.
ARMS = ("plain", "plain-rules", "scout", "scout-rules", *CUTS, "briefing-only-rules")


def cut(text: str, patterns: tuple[str, ...]) -> tuple[str, list[str]]:
    """``text`` without each section whose heading matches, and the headings that went. Headings in code don't count."""
    out: list[str] = []
    gone: list[str] = []
    fence, skip = False, 0
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            fence = not fence
        head = None if fence else re.match(r"(#{1,6}) (.+)", line)
        if head:
            level, title = len(head.group(1)), head.group(2).strip()
            if skip and level <= skip:
                skip = 0
            if not skip and any(re.match(p, title) for p in patterns):
                skip = level
                gone.append(title)
        if not skip:
            out.append(line)
    return "".join(out), gone
