---
phase: connector
name: linear
slot: inbound-scan
mode: [consolidation, briefing]
requires: linear
---

## Linear Inbound Scan — Issue Activity

Check for changes to {{USER_NAME}}'s assigned issues and any newly created or assigned issues.

**Linear's tools have two sets of names; use the one you have.** Current (older): `ListIssues` (`list_issues`), `RetrieveEntities` (`get_issue`), `QueryProjectActivity` (`get_status_updates`, `list_comments`), `CreateIssue` or `UpdateIssue` (`save_issue`), `PostComment` (`save_comment`). With the current ones:
- `ListIssues` needs a `view`: `{"type": "User", "userId": "<UUID>", "facet": "assigned"}` for {{USER_NAME}}'s issues (`GetCurrentUser` gives the UUID), or `{"type": "MyActivity"}`. Its `filter` takes `{"updatedAt": {"$after": "<ISO time>"}}` and `{"title": {"$contains": "<text>"}}`: no `gte`, and nothing on an issue's identifier.
- `QueryProjectActivity` takes `projects: [{"id": "<UUID>"}]` (up to 10), `include: ["comments", "updates"]` and `dateRange: {"from": "<ISO time ending in Z>"}`.
- `UpdateIssue` and `PostComment` take a UUID, not PROJ-123: fetch the issue with `RetrieveEntities` first and use its `id`.
- For any other field, call `DescribeEntityTypes` instead of guessing.

### {{USER_NAME}}'s Own Linear Activity Since Last Run (delta-scan — surface this first)

Report what {{USER_NAME}} did in Linear since the last run — the issues {{USER_NAME}} created, moved (state change), commented on, or edited. It is the Linear analog of the Slack outbound scan and a primary signal of completed/in-progress work. List each issue under `### Your Linear Activity` in today's 📋 Scout Digest (identifier, what {{USER_NAME}} did, where it stands now), and lead the wrap notification with it — never silently omit it. The digest is shared by the day's runs: name each issue on a line this run writes or updates, since a line left as an earlier run wrote it doesn't count.

- **Pre-fetched when the vault has a Linear API key** (`~/.scout-secrets/linear-api-key`): `.scout-cache/session-context.json` holds `linear_own_activity` (one row per issue, with {{USER_NAME}}'s `actions`) for the window from `linear_own_activity_since`. Report those rows; don't re-query Linear for them. When `linear_own_activity_truncated` is true a fetch limit cut the list: also check Linear for what's past it.
- **Otherwise** (`linear_own_activity` is null; `linear_own_activity_status` says why), build it from Linear: issues updated since `linear_own_activity_since`, keeping only {{USER_NAME}}'s own actions. If it comes back empty for a normally-active window, re-fetch before writing `- None since <when>`. If Linear can't be read, write `- Linear unavailable: <error>`.
- **Dated issues assigned to {{USER_NAME}}** are pre-fetched with the same key as `linear_assigned_due` (each open one with a due date, whoever touched it). Each needs a task line in a tier, with `due <date>` and `Refs: <identifier>`, not only a digest line; the `tier-ceiling` check (*Pre-Commit Checks*, *Deadline-Distance Ceiling*) names any that has none.
- **Re-fetch fast-moving issues at compose time:** any issue you're about to cite with a state framing ("In Review", "blocked") must be re-read at compose time, not carried from cache (mirrors the Gmail/Pattern #43 rule).
- **Before committing**, the action-items phase's `scoutctl action-items precommit` runs the `linear-delta` check. A FAIL names what's missing: add it and run it again.

---
phase: connector
name: linear
slot: inbound-scan
mode: [consolidation, briefing]
requires: linear
runs_in: [laptop, agnes]
---

### Project-Update Polling for {{USER_NAME}}-Led Projects (leadership pings)

The issue list + issue comments **miss project-level status-update comments**, which is where leadership often pings. For every Linear project {{USER_NAME}} leads or owns, list its status updates and the comments on them since the last run (`QueryProjectActivity`, or `get_status_updates` and `list_comments`).

**Leadership-ping headline rule:** if a project-update comment on {{USER_NAME}}'s own project comes from someone with a managerial/leadership relationship to {{USER_NAME}} (`.scout-cache/session-context.json` → `people_context.owner_managers` lists them, from the ontology's `manages`/`managed_by`/`reports_to` relations, when its `generated_at` is today; for someone not listed, or with no file from today, check `people.md` or `scout/scripts/scoutctl kb related <person>`), auto-promote it to the run summary's 🔴 headline — a manager's ask on {{USER_NAME}}'s project is the highest-priority inbound signal and must not be buried.

---
phase: connector
name: linear
slot: inbound-scan
mode: [consolidation, briefing]
requires: linear
---

### Status Changes

List issues (`ListIssues` or `list_issues`) filtered to {{USER_NAME}}'s assignments to check for status changes since the last run. Status transitions to watch for:
- **To Do -> In Progress**: Someone (or {{USER_NAME}}) started working on it
- **In Progress -> In Review**: Work is done, awaiting review
- **In Review -> Done**: Issue resolved
- **Any -> Cancelled/Duplicate**: Issue no longer relevant
- **Backlog -> To Do**: Issue was prioritized — new commitment

For each status change, update the KB issue tracker file and note implications for action items.

### Newly Created Issues

Check for issues created since the last run that are assigned to {{USER_NAME}} or are in projects/teams {{USER_NAME}} belongs to. New issues may represent:
- New work assignments
- Bug reports needing triage
- Feature requests needing evaluation

### Newly Assigned Issues

Check for issues recently assigned to {{USER_NAME}} that weren't assigned before. These are direct new action items.

### Comments and Updates

Check for new comments on {{USER_NAME}}'s assigned issues. Comments may contain:
- Questions needing {{USER_NAME}}'s response
- Status updates from collaborators
- Blockers or dependency changes
- Review feedback

---
phase: connector
name: linear
slot: query
mode: [briefing]
requires: linear
runs_in: [laptop, agnes]
---

## Linear Query — Briefing Data Gathering

### All Assigned Issues

Get all issues currently assigned to {{USER_NAME}} (`ListIssues` or `list_issues`). For each issue, note:
- **Title and identifier** (e.g., PROJ-123)
- **Current status** (Backlog, To Do, In Progress, In Review, Done)
- **Priority** (Urgent, High, Medium, Low, None)
- **Project/parent** if applicable
- **Recent updates** — any comments or status changes in the past 24 hours
- **Labels/tags** that indicate category or urgency

### New Issues Since Yesterday

Filter for issues created in the past 24 hours in {{USER_NAME}}'s teams/projects. Even issues not assigned to {{USER_NAME}} may be relevant context (e.g., a teammate's bug report that affects {{USER_NAME}}'s project).

### Priority Check

Flag any issues that are:
- **Urgent priority** and not yet In Progress
- **High priority** and stuck in the same status for more than 2 days
- **Blocked** (has a "blocked" label or comment indicating a blocker)

---
phase: connector
name: linear
slot: cross-check
mode: [consolidation, briefing]
requires: linear
---

## Linear Cross-Check

Before promoting any candidate action item to To Do, verify against Linear:

**Does a ticket already exist for this?** Search Linear issues by keyword to see if this action item is already tracked as a formal issue. If a ticket exists:
- Link the action item to the ticket (include the issue identifier)
- Use the ticket's status as the source of truth for progress
- Don't create a duplicate action item if the ticket is already being tracked

**Has it already been resolved?** Check if a related issue was recently moved to Done or Cancelled. Common pattern: a meeting generates "we need to fix X" but X was already fixed yesterday via a Linear issue that was closed.

**Is the status current?** If the action item references a known issue, verify the issue's current status in Linear matches what the KB says. If the KB says "In Progress" but Linear says "Done," the action item should be marked Done.

---
phase: connector
name: linear
slot: update
mode: [consolidation, briefing]
requires: linear
---

## Linear-Sourced KB Updates

After scanning Linear, update the knowledge base with current issue data. **Issue status staleness is the most common form of KB rot** — treat this update step as critical. Find the notes to update through `scoutctl kb`, never `cat`, `ls`, `find`, `grep` or Glob in `knowledge-base/`: `scout/scripts/scoutctl kb name-lookup <name>` for a person, `kb resolve <name>` for a project or other note, `kb read <path>` for one you aren't changing. Open a note with Read only to edit it.

### Issue Tracker Sync

The issue tracker file is a thin index: one short row per tracked open issue. For every row:
1. **Verify the state matches Linear** and fix a stale cell in place, immediately.
2. **Move a Done/Cancelled issue** to the archive file (e.g. `issues-archive.md`) as one line.
3. **Put new context in the project's `knowledge/` notes**, cited with the Linear URL, never in the index.

### Spot-Check Requirement

Every run must spot-check at least 2-3 issue statuses against Linear as the source of truth. Pick issues that:
- Belong to a high-priority project (most impactful if stale)
- Haven't been verified recently (check the file's `last_verified:` frontmatter, or an older file's "Last verified" line)
- Are referenced by current action items (most likely to cause errors if stale)

### New Issues

Add each newly tracked issue as one row under its project: linked identifier, what it is, state, why it's tracked.

### Project File Updates

If issue changes affect an active project (a completed milestone, a resolved blocker), update its page's Where it stands or What's next, and its `knowledge/` notes.

---
phase: connector
name: linear
slot: writeback
mode: [consolidation, briefing]
requires: linear
---

## Linear Write-Back — Attempt the Write When Directed

When {{USER_NAME}} issues a directive that maps to a Linear write — move an issue to Done, (re)assign, add a comment, set a label, change priority — **attempt the write via the Linear MCP first** rather than only flagging it for {{USER_NAME}} to do manually. Use `UpdateIssue` or `save_issue` (state/assignee/labels/priority), or `PostComment` or `save_comment`, whichever your connector has. The first of each pair needs the issue's UUID from `RetrieveEntities`.

Handle the three outcomes explicitly:

1. **Success** → confirm in the run summary with the change and the issue id ("moved PROJ-123 → Done").
2. **Permission denied** → surface the exact gap and the fix ("Linear MCP lacks write scope — enable it in the connector's OAuth settings"), then fall back to flagging the change as a manual action item so it isn't lost.
3. **API error** → note the error briefly and fall back to the manual flag.

Never silently skip a write directive. Either it succeeded (confirm it) or it didn't (say why + leave a manual action item). Treat a write the same way as any other claim: cite the resulting state from Linear, don't assume the write took.
