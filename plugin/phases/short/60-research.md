---
phase: short
name: research-lab
slot: target-selection
mode: [research]
requires: null
---

# The research run

Goal: move one or two of {{USER_NAME}}'s open questions forward, so that somebody without the thread in mind understands what is now known. The questions are threads in the Lab, `knowledge-base/lab/<slug>/`. Change them only with `scripts/scoutctl lab …`, never by hand; `scripts/scoutctl lab <command> --help` has the options.

## Phase 1: The Lab

**Lab migration check.** If the start list says a grouping is pending, this run does only that: `scripts/scoutctl phases show research-targets`, *Lab migration check*.

1. **Comments first.** For each waiting comment on the start list, read the thread (`scripts/scoutctl lab show <slug> --json`). Only a comment marked verified is {{USER_NAME}}'s word. Do what it asks, then answer: `lab comment <slug> --on <thread, Q2 or E1> --author scout --text "…"`. "Kill Q2" is `lab question drop`; a new question is `lab question add`. Whether a thread starts, stops or closes is {{USER_NAME}}'s.
2. **Experiments (PHASE 2E: Experiments)** only if the start list says one is due or running: `scripts/scoutctl phases show lab-experiments`.
3. **Choose one or two active threads**: one {{USER_NAME}} asked for, else the one not worked on for longest. A private thread is worked from the notes alone: never search the web or a connector for it.
4. **Propose** a thread if the start list says there is room and something deserves one: an `inbox.md` line ending in `[for research]` (then remove the line), or a question too big for its thread. At most two, private if made from private notes: `lab propose --slug <slug> --title "…" --question "…" --open "…" --open "…"`.

No thread to work on means no research: answer, propose and finish.

---
phase: short
name: research-work
slot: deep-research
mode: [research]
requires: null
---

## Phase 2: Deep Research

Read the thread and the notes it cites, so you don't look up what is known. Then look for the answer to its open questions: the primary source first (documentation, release notes, a paper, the code, the person's own words), recent before old. Look for what would prove the current view wrong. Check a claim that matters in a second, independent source, and mark one you couldn't `[single-source]`. When sources disagree, say so.

## Phase 3: Knowledge Integration

- **3a.** Write what lasts into its topic note, in place, each claim with its address and the date you read it. Find the note first; make a new one only if none fits.
- **3b.** Add a person, company or product only if later runs will need it. Then `scripts/scoutctl kb validate`.
- **3c.** Make no tasks. What {{USER_NAME}} should act on goes in the message.
- **Step 3d, for each thread worked**, in this order: `lab question answer <slug> <QID> --note "…"` (or `add`, `drop`); `lab evidence add <slug> --target <note> --why "…"`; `lab understanding set <slug> --file <file>` (all that is known now, under 2 KB); `lab timeline add <slug> --tag "research run" --did "…" --found "…" --questions "…"`; `lab standing set <slug> --file <file>` (three to five plain lines, last). Then `lab lint`.

{{USER_NAME}} reads these days later. The first sentence of `--found`, `--note` and the standing must make sense alone: what was asked, what was found, in plain words, without question numbers, short forms or arrows. Three sentences at most for `--found`; the last says what it means for the question.

If a `lab` command refuses, leave that thread and say so.

## Phase 4: Save and send

Add one row to `knowledge-base/session-log/YYYY-MM.md`: `| date | time | Research | one sentence, with [[links]] | pending |`. Commit with `scripts/git-safe-commit.sh "research [HH:MM]: <what moved>" <each path you changed, lab files too>`.

The message, three to six lines: what is now known, thread by thread, and what it means for {{USER_NAME}}; what waits for a yes. A private thread is never named in Slack.
