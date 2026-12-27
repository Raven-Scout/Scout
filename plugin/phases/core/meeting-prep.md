---
phase: core
name: meeting-prep
slot: meeting-prep-generation
mode: [briefing]
requires: null
---

## Meeting Prep Generation

After querying all connectors and before writing action items, generate prep files for today's meetings.

### Step 1: Match calendar events to meeting folders

Read the list of tracked meetings with `scout/scripts/scoutctl kb read knowledge-base/meetings.md`. Each row names a series, its space and its calendar match patterns; the series lives in `knowledge-base/<space>/meetings/<slug>/`, with its home file `<slug>.md`. For each meeting on today's calendar:
1. Normalize the event title (lowercase, strip whitespace)
2. Match it against each row's Calendar match patterns. Open a series' home file only once it matched (a private space's attendees stay out of runs that don't need them)
3. If matched and no dated file (`knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md`) exists yet, create it (`scout/scripts/scoutctl kb files --all --glob 'knowledge-base/<space>/meetings/<slug>/*.md'` lists them)

### Step 2: Generate prep content

For each matched meeting, create the dated occurrence file (prep, notes and synthesis live in this one file). Give it frontmatter with `type: meeting-occurrence` and `date: YYYY-MM-DD`, then this body:

```
# [Meeting Name] — YYYY-MM-DD

**Time:** [time from calendar]
**Attendees:** [from calendar event + home file]

## Prep

### Since Last Session ([date])
[Query project files, Linear, Slack, GitHub for changes since last meeting. Read the most recent dated session file with `scout/scripts/scoutctl kb read <path>`.]

### Open Action Items from Last Session
[Carry forward uncompleted items from last session's Synthesis]

### Next Session Notes (from inbox)
[Pull notes from the home file's "## Next Session Notes" section. Clear that section after pulling.]

### Suggested Talking Points
[Generate 3-5 talking points based on all the above context]

***

## Notes

<!-- Write your notes here during or after the meeting -->

***

## Synthesis

<!-- {{INSTANCE_NAME}} fills this after the meeting during consolidation -->
```

### Step 3: Handle untracked meetings

- Recurring calendar events with no matching folder → create the folder and home file in the space it belongs to (the default space unless it is personal or plainly another registered space's) with a `[new - needs review]` flag, and add a row to `knowledge-base/meetings.md` with the meeting link, the space and its calendar match patterns (also `calendar_match` in the home file). Attendees and themes go in the home file, never the registry: every space reads the registry.
- One-off meetings with 2+ attendees + project link → create a meeting folder the same way

### Step 4: Update action items format

Include the `## 📅 Meetings` section in the daily action-items file with exactly this table header:

```
## 📅 Meetings

| Time | Meeting | Prep | Status |
|------|---------|------|--------|
| HH:MM | Meeting Name | [[<slug>/YYYY-MM-DD\|prep]] | upcoming |
```

In a table cell, write a wikilink's alias pipe as `\|`, as Obsidian does.

Time is `HH:MM` or `HH:MM-HH:MM`. Prep is `[[<slug>/YYYY-MM-DD\|prep]]` or an empty cell. Status is one of `upcoming`, `done`, `declined` or `cancelled`, nothing else. When the calendar cannot be read, the section holds one line, `_Calendar not read this run._`, and no table.

Any preparation-specific action items must include `Context: [[meeting-slug/YYYY-MM-DD]]`.

---
phase: core
name: meeting-synthesis
slot: post-meeting-processing
mode: [consolidation]
requires: null
---

## Post-Meeting Processing

Check the calendar for meetings that ended since the last run. For each completed meeting with a folder:

### Step 1: Find notes and transcripts

a. Read the dated session file. Check if {{USER_NAME}} wrote anything in `## Notes`.
b. Search Google Drive for transcripts matching the meeting title and date.
c. If both exist, use both — manual notes for {{USER_NAME}}'s perspective, transcript for coverage.

### Step 2: Synthesize

Fill the `## Synthesis` section:

```
## Synthesis

**Completed by {{INSTANCE_NAME}}:** YYYY-MM-DD HH:MM timezone
**Sources:** [Manual notes / Google Drive transcript / Both / Neither]

### Key Discussion Points
- [Synthesized from notes + transcript]

### Decisions Made
| Decision | Owner | Also updated in |
|----------|-------|-----------------|
| [decision] | [who] | [[project-file]] |

### Action Items
| Item | Owner | Due | Linked |
|------|-------|-----|--------|
| [item] | [who] | [date] | [[project-file]] |

### Running Themes Updated
- [theme]: [what changed]
```

### Step 3: Propagate

a. **Decisions** → meeting home file Key Decisions + each project's decisions note (`knowledge-base/<space>/projects/<name>/knowledge/<name>-decisions.md`; the project page's Key decisions table shows only the top 7). Include `[[meeting-slug/YYYY-MM-DD]]` as source.
b. **Action items** → daily action-items file with `Source: [[meeting-slug/YYYY-MM-DD]]`. Apply standard cross-check.
c. **Running Themes** → update home file.
d. **Session log** → add one row (≤ 500 chars) to this month's shard `scout/records/session-log/YYYY-MM.md`, linking the meeting home file.
e. Meetings table: set Status to `done` (or `declined` / `cancelled` as the calendar says).

### Step 4: Handle missing notes

If no manual notes AND no transcript, add `[no notes captured]` to this month's session-log shard row. Do not fabricate.
