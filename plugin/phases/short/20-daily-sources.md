---
phase: short
name: sources
slot: inbound-scan
mode: [briefing, consolidation]
requires: null
---

## Your sources

Read each of these since the last run, in both directions. What {{USER_NAME}} sent, merged, answered or closed is the proof that a task is done.

---
phase: short
name: slack
slot: inbound-scan
mode: [briefing, consolidation]
requires: slack
---

- **Slack**: messages to {{USER_NAME}}, the channels in `knowledge-base/channels.md`, and `from:<@{{USER_SLACK_ID}}>`. {{USER_NAME}} (`{{USER_SLACK_ID}}`) also writes to you there.

---
phase: short
name: calendar
slot: inbound-scan
mode: [briefing, consolidation]
requires: calendar
---

- **Calendar**: today and the next workday, with what was moved or cancelled.

---
phase: short
name: email
slot: inbound-scan
mode: [briefing, consolidation]
requires: email
---

- **Mail**: from people, not newsletters; and what {{USER_NAME}} sent.

---
phase: short
name: github
slot: inbound-scan
mode: [briefing, consolidation]
requires: github
---

- **GitHub** (`gh`, user `{{GITHUB_USERNAME}}`): review requests, {{USER_NAME}}'s own pull requests, and merges in {{GITHUB_REPOS}}.

---
phase: short
name: drive
slot: inbound-scan
mode: [briefing, consolidation]
requires: drive
---

- **Drive**: documents that were shared, changed or commented on, meeting notes above all. Read it on every weekday.

---
phase: short
name: granola
slot: inbound-scan
mode: [briefing, consolidation]
requires: granola
---

- **Granola**: the transcripts of new meetings.

---
phase: short
name: fathom
slot: inbound-scan
mode: [briefing, consolidation]
requires: fathom
---

- **Fathom**: the summaries of new meetings, and the transcript where one is unclear.

---
phase: short
name: claude-sessions
slot: inbound-scan
mode: [briefing, consolidation]
requires: claude_sessions
---

- **{{USER_NAME}}'s Claude sessions**: `scripts/scoutctl phases show claude-sessions` has the two commands. Three or more sessions in one repository belong to a task.

---
phase: short
name: linear
slot: inbound-scan
mode: [briefing, consolidation]
requires: linear
---

- **Linear**: issues given to {{USER_NAME}} and what changed in them, comments too. Each open issue of {{USER_NAME}}'s with a due date has a task line whose `- Refs:` line names it. Scout Digest holds `### Your Linear Activity`: each issue {{USER_NAME}} created, moved, commented on or edited since the last run, with where it stands now, or `- None since <the last run's time>`. `.scout-cache/session-context.json` has them ready when `linear_own_activity` isn't null.

---
phase: short
name: telegram
slot: update
mode: [briefing, consolidation]
requires: telegram
---

### Telegram messages from {{USER_NAME}}

When the start list says messages wait, follow `scripts/scoutctl phases show telegram` (*Telegram Messages Waiting*): do what they ask, commit, and send one reply.
