---
phase: research
name: Knowledge Integration
slot: integration
mode: [research]
requires: null
---

# PHASE 3: KNOWLEDGE INTEGRATION

## Step 3a: Update Topic Notes

Update (or write) the topic notes the findings belong in: expand thin sections, update verification dates, mark unverified web claims `[single-source]`, and cite sources (URLs, dates accessed).

## Step 3b: Extend the Knowledge Graph

- Add relationships found; create an entity file only for a significant new entity (a competitor, a technology, a person)
- Run `scout/scripts/scoutctl kb validate` after changes
- A new note built from private material gets `visibility: private` (see the privacy phase)

## Step 3c: Flag Actionable Insights

If research reveals something {{USER_NAME}} should act on, note it in the wrap (Phase 4); if urgent, flag it for the next consolidation run. Do NOT create action items (that's consolidation's job). A finding that suggests changing Scout goes to the research→Scout findings path (the vault's findings log, if it has one; otherwise, its insights line in the wrap), never a Scout edit.

## Step 3d: Update the thread

After the topic notes, per thread worked:

- `scout/scripts/scoutctl lab understanding set <slug> --file <tmp>`: the whole Current understanding, rewritten, under 2 KB.
- `lab question answer <slug> <QID> --note "…"`, or `drop` (Step 1b's rule) or `add`, as the questions moved.
- `lab evidence add <slug> --target <note> --why "…"` for each topic note used.
- One `lab timeline add <slug> --tag "research run" --did "…" --found "…" --questions "…" [--steers "…"]` per thread worked. Each field is a sentence a cold reader understands, never a commit subject or a file list; `--found` follows **Plain findings** below; `--steers`: the owner comments handled.
- `scout/scripts/scoutctl lab standing set <slug> --file <tmp>`: last, after `timeline add`, for every thread this run worked: rewrite Where it stands: three to five plain lines on what the thread now believes, for a reader with a minute (at most 800 characters).
- `scout/scripts/scoutctl lab lint`: fix the `lab-studies` warnings for the threads you worked, such as a study note whose `thread:` names no thread or a done study with no date. A `lab-writing` warning names a newest `--found` too thin to read alone, or whose first sentence the page cuts: no command rewrites an entry, so write your next run's properly.

**Plain findings.** {{USER_NAME}} reads these on the Lab page days later, without the thread in mind, and the first sentence of `--found` is shown alone as the entry's headline, cut at 200 characters. So a `--found`:

- stands alone: it says in plain words what was asked, then what was found. Never "None do." or "None found:";
- gives one finding per sentence, the most important first, three sentences at most;
- says what a term or a model is the first time it names one;
- ends on what this means for the thread's Question;
- has no semicolon chains, arrows, question or experiment IDs (those go in `--questions`) or abbreviations the reader was never given.

Not: "None do. Hash check missed 3/40; length rule worse → Q2 open."
But: "No cheap check tried so far reliably notices when a stored summary no longer matches its page. The best one, which compares a fingerprint of each section before and after an edit, missed 3 of 40 changed pages. So the thread's question stays open: the fingerprint check can't yet be trusted alone."

Write the Current understanding, Where it stands, an answer's `--note` and an experiment's `--one-line` in the same plain words, each at its own length (three sentences is `--found`'s limit); the first sentence of a `--note` or `--one-line` is a headline too.
