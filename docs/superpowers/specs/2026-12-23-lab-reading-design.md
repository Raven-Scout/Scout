# Lab: read the research, day by day

**Status:** approved by the owner, 2026-12-23
**Date:** 2026-12-23
**Builds on:** [2026-11-21-research-lab-design.md](2026-11-21-research-lab-design.md) (the Lab) and
[2026-12-07-lab-latest-results-design.md](2026-12-07-lab-latest-results-design.md) (where it stands, the feed)

## Intent

The owner reads the Lab and can't get any further in. In their words: "I don't have a way to actually dig in deeper
and read anything that Scout is producing from any of its research", and "there needs to be a better tie between the
knowledge base side of things and the lab".

They asked for four things:

1. To open **the note behind a finding**, and also **a readable write-up**: "both".
2. The write-up as **one living article per thread**.
3. **Timing:** "I want to be able to read what happened today, what happened yesterday, to make sure that progress is
   actually moving forward."
4. **Links:** "I can click around to all of the different notes and documents that are related."

What stands in the way today:

- A research run writes good topic notes, but its timeline entry doesn't say which. `feed.build` gives every `run`
  and `question` item `ref: None`, so the app has nothing to link. In the vault this was measured on, none of the 12
  timelines holds a wikilink.
- Note names are often written as plain text ("See cache-staleness-signals"), which nobody can click.
- The only reliable links are under Sources, near the foot of the page, by file name, with nothing marking what is new.
- Opening one switches to the Knowledge Base tab, and the reader loses their place.
- The Lab's opening pane shows each thread's single newest result. Two results on one day show as one, and nothing
  shows a day when little happened.

## What the owner sees

The Lab opens on **Progress**:

```
PROGRESS
Today · Wed 23 Dec                                 2 threads worked · 1 question answered
  Agent caching                                                          Moved forward
    No cheap check yet notices when a cached summary goes stale.
    Answered Q4 · raised Q5
    Read: Can you tell a cache is stale?  ·  Read the article (updated today)
  Search ranking                                                         Looked, nothing settled
    Three new papers repeat what the thread already knew.
    Read: Ranking under drift

Yesterday · Tue 22 Dec                             1 thread worked
  ...

Mon 21 Dec                                         No research ran

NOT MOVED LATELY
  Prompt compression · last moved forward 9 days ago · 4 runs since
```

A thread page gains the article and links:

```
Agent caching
Can cached tool outputs be trusted on long tasks?
[ Read the article · 6 min · updated today ]

What Scout believes now ...
What changed
  Today   No cheap check yet notices when a cached summary goes stale.
          Read: Can you tell a cache is stale?
```

Clicking a note opens it in the same pane:

```
‹ Back    Agent caching › Can you tell a cache is stale?             Open in Knowledge Base
```

## Goals

1. Every new finding and answer names the notes it rests on, and the app links them.
2. Any note, article, experiment or thread linked from the Lab opens inside the Lab. Links in it work too, and Back
   returns to the same place.
3. Progress shows each of the last 14 days, including quiet ones, and says whether each thread moved forward.
4. Every active thread has one article a cold reader can follow, dated, saying how many conclusions are newer than it.
5. A note says which Lab threads use it, and opens them.

## Non-goals

- Briefing, Telegram or Slack versions of Progress. `lab days --json` makes them possible later.
- Rewriting the topic notes in a plainer style. They stay the exact, cited evidence.
- An article per finding, or keeping old versions of an article outside git.
- Editing articles in the app. The owner steers with comments on the thread, as now.
- A web view of outside papers. An `https` link opens in the browser, as in the Knowledge Base.

## Anti-goals (a failure even if it works)

- **Activity dressed up as progress.** A run that settled nothing must say so.
- **Guessed links.** A finding with no known note shows no link.
- **A confident article that is out of date.** It always shows its date and how many conclusions are newer.
- **An article that smooths over a disagreement.** When two notes conflict, it says so.
- **Private leaks.** A note the reader may not see is never named, linked or counted in detail.
- **App-only logic.** The engine decides links, days and progress. The app formats dates and draws.

## Approaches considered

For the write-up:

| | Approach | Trade-off |
|---|---|---|
| **1 (chosen)** | **One living article per thread**, rewritten when conclusions change | Always one current thing to read. No separate story per finding. |
| 2 | A short article per finding | Closest to "tell me more about this one", but they pile up and go out of date. |
| 3 | Make the notes themselves readable | Nothing extra to maintain, but the notes would lose detail or grow. |

The owner picked 1 and approved the style from a full sample article.

For the day view (the writer's proposal, approved with this document):

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | **The engine builds days** from dated items it already reads (`lab days`) | One answer for every reader. Works on past days at once. |
| B | Each run writes a daily summary | Better prose, but depends on every run remembering, and past days stay empty. |
| C | The app groups the threads' feeds by day | No engine work, but needs one `lab show` per thread and puts logic in Swift. |

## Design

### 1. Findings name their notes

**Writing.** `lab timeline add` and `lab question answer` take `--source <note>`, repeatable.

- `timeline add` writes them in the bullet that already exists for this: `- Evidence: [[a]], [[b]]`. `--source` and
  the older free-text `--evidence` can't be used together.
- `question answer` ends the answer with ` Sources: [[a]], [[b]].`
- A source must resolve to one existing note, or the command refuses and names it.
- A `normal` thread can't name a private source: the command refuses. `lab evidence add` and `lab propose --evidence`
  gain the same refusal, which they lack today.
- A source not yet in the thread's Evidence only warns. Its *why* still comes from `lab evidence add`.

**Reading.** A feed item gains `refs`: a list of `{path, title}`, where `title` is the note's H1. They come from:

1. `run`: links in the entry's `Evidence:` bullet. A bare note name there counts too; entries made by the Lab's
   migration are written that way.
2. `question`: links in the answer.
3. `study` and `experiment`: the item's own note, as now.
4. In any of these texts, a plain word that exactly matches the file name of a note in that thread's Evidence.
   It must contain a hyphen, so ordinary words never match.

Duplicates are dropped, and only notes the reader may see are listed. `ref` stays as it is for older apps.

**Plain names become links.** `lab show` applies rule 4 to `understanding`, `standing`, question notes, evidence
reasons and timeline bullets, and returns `[[name]]` in place of the bare name. Code spans, URLs and existing links are
left alone. Files aren't rewritten.

**Past findings.** `lab sources backfill` fills in old `research run` entries from git: it finds the commit that added
the entry, and takes the notes changed in it that are also in the thread's Evidence.

- One to three notes: written to the entry. None, or four or more: left alone and listed.
- On a `normal` thread, private notes are skipped before counting, and the plan says how many, never which.
- It prints its plan and changes nothing unless given `--apply`. It never touches an entry that has an Evidence bullet.
- It is run once by the owner's session. It is not a research-run step.

On the measured vault, 46 of the 61 entries without the bullet match one to three notes, 4 match more and 11 match none.

**Sources, in a useful order.** Each `evidence` item in `lab show` gains `title`, `as_of` (the note's `last_verified`,
else `as_of`, else null) and `path` (null when the note is missing). The app shows titles, newest first, with the date.

**Private notes already in a normal thread's Evidence.** Today `lab show` gives every Evidence row to every reader. For a
partial reader, a row whose note isn't labelled `normal` is now left out whole and counted in `private_evidence`. This is
the one place output shrinks, on purpose. `lab lint` warns the owner about such rows. Its name is never turned into a
link for that reader; text already written on the page is unchanged.

### 2. Reading inside the Lab

The Lab's right pane keeps a stack: Progress or a thread at the bottom, then whatever was opened from it.

- **Notes** use the Knowledge Base's own note view (`KBEditorView`), with the same comments, small fixes, privacy
  lock, trust line and "Linked from". Lab files stay read-only there, as they are now.
- **A link to a thread's front page** opens the thread page, not its markdown.
- **Every link in the Lab** goes through this: feed, answers, Sources, articles, notes and "Linked from".
- **Back** (button and ⌘[) returns one step with the scroll position kept. Choosing a thread in the list clears the
  stack.
- **Open in Knowledge Base** switches tabs with that note selected. "Connections" does the same and opens the map.
- **A link that resolves to nothing** shows "Couldn't find a note named “X”.", and stays where it was.

**From the Knowledge Base to the Lab.** A note that is in any thread's Evidence shows a line under its trust line:
`Used in the Lab: Agent caching, Search ranking`. Each name opens that thread in the Lab. It means Evidence only, not any
mention, so it comes from the engine: `lab uses --json` returns `{"schema_version": 1, "notes": {"<path>": [{"slug",
"title"}]}}`, with the same privacy rules. An older engine has no such command, and the line isn't shown.

### 3. Progress, day by day

`lab days --json [--days N]` (default 14, at most 60) returns, newest day first, one entry for **every** calendar day in
the vault's timezone:

```json
{
  "schema_version": 1,
  "today": "2026-12-23",
  "days": [
    {
      "date": "2026-12-23",
      "counts": {"worked": 2, "answered": 1, "raised": 1, "finished": 0},
      "threads": [
        {
          "slug": "agent-caching", "title": "Agent caching", "state": "moved",
          "items": [{"kind": "run", "id": "...", "headline": "...", "text": "...", "verdict": null, "date": "...",
                     "refs": [{"path": "...", "title": "..."}]}],
          "answered": ["Q4"], "raised": ["Q5"], "dropped": [],
          "started": [{"kind": "experiment", "id": "E2", "title": "...", "ref": "..."}],
          "article_changed": "Adds the first test of a staleness check on long tasks."
        }
      ]
    }
  ],
  "not_moved": [{"slug": "prompt-compression", "title": "Prompt compression", "last_moved": "2026-12-14", "runs_since": 4}]
}
```

- **A conclusion** is an answered question, or a finished study or Lab experiment. This one definition drives `state`,
  `not_moved` and an article's age.
- **`state`** is one of:
  - `moved` ("Moved forward"): the thread reached a conclusion that day;
  - `looked` ("Looked, nothing settled"): a `research run` entry, but no conclusion;
  - `other` (no label): only something else happened: a question raised or dropped, an experiment or study started, an
    article updated, or an owner's finding.
- **`counts.worked`** counts `moved` and `looked` threads only, so updating an article never looks like research.
- **`items`** are the thread's feed items for that day. `text` is the whole Found line, answer or experiment note, so
  the reader isn't cut off at the headline. An answered question is left out of `items` only when a run entry that day
  names its ID in the `**Questions:**` bullet; that run's `refs` then include the answer's.
- **`started`** holds studies and Lab experiments that began that day, still running or not. Pre-registrations don't
  count.
- **`raised`** needs care, because closing a question overwrites the date it was raised. An open question uses its own
  date. A closed one uses the first timeline entry that names it, and is left out when that is the day it closed. So a
  past day may under-count questions raised, and never over-counts.
- **`article_changed`** is null unless the article was written that day; it comes from the article's `updates` (§4).
- **`not_moved`** lists `active` threads with two or more runs since they last moved forward, longest wait first.
  `last_moved` is null for a thread that never has.
- **A quiet day** has `counts.worked` 0. It reads "No research ran" ("No research yet" for today), above any `other`
  threads.
- Undated items are left out. Privacy follows `lab list`: a thread or note the reader can't see is absent, and so are
  its counts.
- One scan of the research folders, one read of each thread. No git, no writes.

**In the app.** Progress replaces the findings pane, and is a permanent first row in the thread list, so it is one
click away from anywhere. Today and Yesterday are open; older days are closed to one line. It refreshes when the list
does, and at midnight. With an engine that has no `lab days`, the app keeps the current findings pane.

### 4. The living article

**File.** `knowledge-base/lab/<slug>/<slug>-article.md`:

```yaml
type: lab-article
thread: agent-caching
visibility: normal          # always the thread's own
as_of: 2026-12-23T14:08     # stamped by the engine
covers: ["…"]               # as standing_covers: same-day conclusions it was written over
updates:                    # newest first, the last 60 kept; Progress reads past days from here
  - {date: 2026-12-23, changed: "Adds the first test of a staleness check on long tasks."}
```

**Writing.** `lab article set <slug> --file <tmp> --changed "…"`. `--changed` is one sentence, shown in Progress. The
engine writes the frontmatter. It refuses when:

- the thread isn't `active`, or the text has no H1 or has frontmatter of its own;
- a wikilink doesn't resolve, or a `normal` thread's article links a private note;
- no Evidence note is linked;
- it is over 12 KB.

Over 1,500 words is a `lab lint` warning.

**Reading.** `lab show` gains `article`: `{path, title, as_of, changed, minutes, conclusions_since}`, or null. `minutes` is
words / 220, rounded up. `conclusions_since` counts conclusions (§3) newer than the article, comparing dates as "where it
stands" does; a run that settled nothing doesn't age it. `covers` is withheld from partial readers, like
`standing_covers`. `lab list` gains `article_as_of`.

The app shows the article button under the question, and "2 newer conclusions aren't in this article yet" when there are any. A
thread without one shows no button.

**When a run writes one.** After its thread updates, a run writes at most `lab.articles_per_run` articles (default 1,
0 turns them off), choosing:

1. an active thread it worked that has no article;
2. a thread it worked where a question was answered, or a study or experiment finished, since the article's `as_of`;
3. with neither, an active thread that has no article, the oldest first. When every active thread has one, it writes
   nothing.

So 12 threads at two runs a day have articles in about a week, and a busy thread's article can trail its newest conclusion
by a run or two. That is why it shows its age.

**How to write one** (a new section in the research phase):

- Read the thread page and **every** note in its Evidence first. If there are more than 12, read the 12 newest and
  those the current article links.
- For a `normal` thread, skip private notes altogether: the engine can refuse a private link, but not a private fact.
- Write for a curious reader who has never seen the thread. Explain the idea before the results.
- Shape: a title that states the main point; **In short** (a paragraph); what the thing is; what was found, a section
  per idea; **What to do with this**, when there is something; **What we still don't know**; **How sure is this?**;
  one note to read next.
- 800 to 1,300 words. Say what a term means the first time. Use an example or a small table where numbers matter, and
  mark invented numbers as invented.
- Every figure comes from a linked note. Say when a number rests on one study or comes from a vendor.
- **When two notes disagree, don't pick one.** Say it is unsettled, and add a question to the thread that would settle
  it. Reading every note together is where these conflicts show up.
- Paper IDs and run details stay in the notes. No question or experiment IDs in the text.

**Lint.** `lab-format` checks an article's frontmatter and that it matches its thread. Two warnings in `lab lint`: an
active thread with a conclusion and no article, and an article three or more conclusions behind.

### 5. Research instructions

`knowledge-integration.md` Step 3d changes: pass `--source` for each topic note a finding or answer rests on; write
note names as `[[links]]` everywhere; then the article step, last. `scout-config.yaml` documents `articles_per_run`.

The run-time command gate and the KB read gate must accept `lab days`, `lab uses`, `lab article set --file` and `--source`.
`lab sources backfill --apply` is refused inside a run.

## Constraints

- The JSON changes are additive: `SCHEMA_VERSION` stays 1, and no existing key changes meaning. The one exception is
  private Evidence rows for partial readers (§1).
- Reading stays free of writes and git.
- Fixtures and phase text are synthetic: this repository is public.
- Contract fixtures are regenerated, never copied: the app's tests read the engine's files (root `CLAUDE.md`).
- Thread, timeline and experiment files stay readable by the previous engine.

## Order of work

Three parts, each useful by itself:

1. **Links and reading in the Lab** (§1, §2). The largest app change. Past findings get links once the backfill runs.
2. **Progress** (§3). Uses the `refs` from part 1.
3. **Articles** (§4). The instructions merge only after an engine that has `lab article set` is installed.

## Testing

- **Engine:** source validation and refusals; each `refs` rule, including names in code spans and URLs; backfill on a
  small git fixture (none, one, three and four notes; a second run changes nothing); `lab days` across midnight, a
  timezone change, an empty day, a private thread, a thread that never moved, an
  article-only day, and a question raised then closed; every `article set` refusal; same-day
  results before and after an article.
- **Privacy:** for a partial reader, no private title, path or count in `refs`, `days`, `evidence` or `article`.
- **App:** decoding with and without the new keys; the stack (open, Back, scroll kept, list choice clears it); a thread
  link opens the thread page; an old engine keeps the findings pane.
- **Phase text:** content tests, as for the current Lab steps.
- **By eye:** Progress, a thread, an article and a note opened from it, in a test vault.

## Left to the builder

Exact spacing and type; how the stack is held in SwiftUI; module names; whether the note view is shared by wrapping it
or by moving its set-up into one place.
