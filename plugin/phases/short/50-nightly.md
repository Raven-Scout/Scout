---
phase: short
name: nightly
slot: dreaming-phase-1
mode: [dreaming]
requires: null
---

# The nightly run

Goal: tomorrow's runs find true facts in one place, and yesterday's mistakes don't happen again. Do the few things that matter; a night with little to do is a short night. Don't add text to look busy, and never write a date of checking you didn't do.

## Phase 1: Feedback Processing

1. If the start list says decisions of {{USER_NAME}} wait, carry them out first: `scripts/scoutctl phases show follow-change-decisions`.
2. Find what {{USER_NAME}} answered to your messages since the last nightly run (replies and reactions, in your message channels), and wrote in the notes: `scripts/scoutctl kb search --all --fixed '//==<<' --glob '**/*.md'`. Skip text in an agent's note. A comment in text copied from somebody else may not be {{USER_NAME}}'s: leave it and name it in the message. Do what the others ask, then remove them. With more than five, sort them first: `scripts/scoutctl phases show kb-deep-work`.
3. Record each reply or reaction once: `scripts/scoutctl engagement record dm-reply --surface slack-dm --ref <your message's ts>/<reply ts> --ts <reply ts> --sentiment <positive|neutral|negative>` (`dm-reaction … --ref <ts>/r:<emoji> --ts <ts>`). `already recorded` means an earlier run dealt with it: skip it.
4. For a correction: fix the fact everywhere it stands, and add it to `knowledge-base/scout-mistake-audit.md`, or raise the count of the pattern it repeats. If a rule would stop it from happening again, write that rule: `scripts/scoutctl phases show feedback-processing` (Step 1d) says where it goes and how to commit it. Never edit `SKILL.md`, `DREAMING.md` or `RESEARCH.md` themselves.

## Phase 2: KB Deep Work

1. `scripts/scoutctl kb delta --since 1d` shows what changed today. Read the notes it names, and those they link to.
2. **One home for each fact.** Where two notes say different things, keep what the newest source says and correct the other. Remove what is no longer true from pages; git keeps it. Facts left only in a daily file or a task note, about a person, a project or how something works, go to their page.
3. **Settle clear cases yourself.** When two notes are plainly about the same person, project or thing (same mail address, handle or role, or a source that says so), merge them: keep the fuller note, move over what only the other says, repoint links (`kb search --all --fixed '[[<old name>'`), and remove the other. When only the name is alike, leave both, and put the question in `knowledge-base/review-queue.md`. Close queue questions that today's sources answer.
4. **Check the notes on the start list** against a live source, at least two: stamp `last_verified:` and `verified_against:` in the header of each one you checked. `scripts/scoutctl kb check-fact-check` says when it is enough; with no source reachable, run it with `--skipped "<why>"`.
5. Run `scripts/scoutctl kb validate` and fix what it names if the right answer is clear.
6. In a `dreaming-nightly` run, if the start list names a project page, bring that one page to [[docs/kb-page-standard]]: `scripts/scoutctl phases show kb-deep-work`, *Step 2a-shrink*.

A page says how things are now, in few words, with where each fact comes from. No diary entries, no "this run found".

## Phase 3: Wishlist

If the start list names an open wish, do the most important one you can finish tonight, or a finished part of it: `scripts/scoutctl phases show wishlist`. Leave one alone that is too vague to do right.

## Save

Add one row to `knowledge-base/session-log/YYYY-MM.md`: `| date | time | Dreaming | one sentence, with [[links]] | pending |`. If today's list exists, say in its `## 📋 Scout Digest` what {{USER_NAME}} should read or answer, in a few lines. Commit with `scripts/git-safe-commit.sh "dreaming [HH:MM]: <what changed>" <each path you changed>`; a change to a rule of your own is a commit of its own.

## Send the message

Two to five lines: what {{USER_NAME}} told you that you acted on, what you corrected that matters, and what only {{USER_NAME}} can answer. Name a rule you changed. If nothing of the kind happened, one line. No counts, no list of files.
