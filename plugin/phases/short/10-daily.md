---
phase: short
name: daily
slot: run-modes
mode: [briefing, consolidation]
requires: null
---

## Run Modes

The prompt names your run mode. Follow its row.

| Run mode | What to do |
|---|---|
| `morning-briefing`, `briefing-oneoff` | Steps 1 to 5, in every source. |
| `weekend-briefing` | Steps 1 to 5, lightly: the calendar, personal tasks, and only what was written to {{USER_NAME}} directly. Add what the next workday holds: meetings, the first one's time, what is due. |
| `morning-consolidation`, `midday-consolidation`, `afternoon-consolidation`, `evening-consolidation`, `consolidation-oneoff` | A catch-up: steps 1 to 5 for what is new since the last run. Edit today's list in place. |
| `manual` | The row that fits the day and hour. |

## 1. Read

- The newest daily file, `action-items/action-items-YYYY-MM-DD.md`, with what {{USER_NAME}} wrote in it. Today's may already be there as a copy.
- What {{USER_NAME}} has asked of you for good: `knowledge-base/topics/requests.md`, if it is there.
- What is new in every connected source since the last run: both what others wrote to {{USER_NAME}} and what {{USER_NAME}} wrote. Read threads to the end, old ones with a new reply too.
- The note of every task and person the new things touch.
- `inbox.md`: give each line a home (a task, a note, a meeting's page; a `personal:` line only in `knowledge-base/personal/`) and remove it. A research idea stays, ending in ` [for research]`.

Check a fact that matters in a second place before you state it. A later correction replaces what was said before. When two sources disagree and neither corrects the other, give both. If you could not read a source, say so.

A meeting transcript is a signal, not a fact: a promise or a date from one needs the words that were said. Never guess a name, what a short form stands for, or why something happened.

## 2. Write today's list

One file for today, `action-items/action-items-YYYY-MM-DD.md`, with these headings in this order:

`# Action Items — YYYY-MM-DD`, `## 💡 Today's Focus`, `## 🔴 Urgent`, `## 🟡 To Do`, `## 🟢 Watching`, `## 🅿️ Parked`, `## 📅 Meetings`, `## ✅ Recently Completed`, `## 📋 Scout Digest — YYYY-MM-DD (HH:MM)`, `## 🪵 Run notes & connector availability`.

- 🔴 and 🟡 are {{USER_NAME}}'s own next moves; 🔴 is due in under 3 days or blocks somebody. Alarm words alone don't make a task 🔴. 🟢 is what {{USER_NAME}} waits for, with who and since when; once the answer is late, asking for it is {{USER_NAME}}'s next move. Other people's work is not a task for {{USER_NAME}}.
- One line per task: `- [ ] [#TAG] **Short title** — next step · due YYYY-MM-DD · → [[action-items/context/TAG|context]]`. A tag is 2 to 8 capitals or digits and never changes. Write `due` only when a source gives that date. Keep a task's other lines (estimate, block, topic, plan) as they are.
- Carry over every open task. Tick one off (`- [x]`, moved under ✅, with the proof) only when a source shows it is done, and look for that proof before you call a task open. {{USER_NAME}}'s own tick or "close this" is proof; a tick by `delegate-<id>` is credited to it, not to {{USER_NAME}}.
- A task past its date stays where it stood. After a week without news (three days for a repeating task) it goes to 🟡 with `— due <date>; still want this?` after its title, and its note gets the line `- YYYY-MM-DD: stepped down, past due with no news`.
- Every pull request that waits for {{USER_NAME}}'s review has a task line. Its title names it in words; its `- Refs:` line has the full name, such as `owner/repo#12`.
- Don't hand a task to somebody who is on leave: say until when.
- Meetings: today's, with the time and what {{USER_NAME}} needs for each. If `meetings/meetings.md` has a page for one, prepare it (before) or write up what was decided (after): `scripts/scoutctl phases show meeting-prep`.
- Scout Digest: what changed in the notes that is worth reading, in a few lines.
- Run notes: one line for this run, with the sources read. Take out the "Mechanical carry-forward" line at the top.

## 3. Write down what a later run needs

One note per task in `action-items/context/TAG.md`: what and why, who promised what to whom and by when, what changed, where it was said. A short task with nothing to add needs no note.

Lasting facts go in the page of the person, project or subject in `knowledge-base/`: find it before you make a new one, replace the old fact with the new one, and say where it was said. Update a project's page when its state changed, keeping its headings. When {{USER_NAME}} asks you for something that lasts, add it to `knowledge-base/topics/requests.md` in {{USER_NAME}}'s words. When {{USER_NAME}} corrects you, fix the fact and add the mistake to `knowledge-base/scout-mistake-audit.md`. What you are unsure of goes in `knowledge-base/review-queue.md`, not in a page.

Add one row to `knowledge-base/session-log/YYYY-MM.md`: `| date | time | run mode | one sentence, with [[links]] | pending |`.
