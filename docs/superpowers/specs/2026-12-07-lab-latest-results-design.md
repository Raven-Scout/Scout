# Lab: where each thread stands, and its latest results

**Status:** design, awaiting the owner's approval
**Date:** 2026-12-07
**Builds on:** [2026-11-21-research-lab-design.md](2026-11-21-research-lab-design.md) (the Lab, shipped in v0.18.27)

## Intent

The owner opens a Lab thread to answer two questions: *what do we know now* and *what happened lately*. Today
neither answer is on the page.

- **Recent results are missing.** Most of a thread's work happens in researcher sessions that write study notes
  into a project folder (`knowledge-base/projects/<project>/research/<id>-<slug>.md`). Those sessions never post
  to the thread. A thread's timeline can end days before its newest three results.
- **What's there is buried and undated.** The timeline sits seventh on the page, under the question, the
  understanding, both question lists and the experiments. Entries back-filled by the migration all carry the
  migration's timestamp, and their real dates survive only inside the text.
- **"Current understanding" has no age.** Nothing says when it was written, or whether results have landed since.

The engine is where everything happens. The macOS app is an optional reader on top of it. So the engine assembles
the feed and the summary, and `lab show` / `lab list` return them. The app only draws them, and Scout's own runs
and briefings can read the same JSON.

## What the owner sees

At the top of every thread page, above the question:

```
WHERE IT STANDS                                   written 3 days ago · 2 results since
Caching tool outputs cuts cost by about a third with no accuracy loss on short tasks. On long
tasks the cache goes stale and accuracy drops 8 points. A freshness check fixes most of it, at
half the saving.

LATEST RESULTS
● running   T4 · freshness check on the long-task set                 started Dec 6
  Dec 7     T3b · Does a TTL beat a freshness check?               KILL — no gain at matched cost
  Dec 7     T3 · Does caching hurt long tasks?                     PASS — −8 points past 40 steps
  Dec 4     Q5 answered · Has anyone measured cache staleness?     One paper, short tasks only
  Dec 4     research run · literature on agent caching             Two systems, neither costed
  … 6 older
```

The thread list row shows the newest result instead of only a run count:
`Latest: T3b — KILL, no gain at matched cost · 2 days ago`.

## Goals

1. Every active thread shows a short, dated "where it stands", and how many results have landed since it was
   written.
2. Every active thread shows a feed of its finished results, newest first, by each result's own date, plus one
   "running now" line per study in progress.
3. The feed is derived from files that sessions already write. No session has to remember to post.
4. `lab show --json` and `lab list --json` carry it all, so any reader gets the same answer.
5. `lab lint` names the gaps that make the feed wrong: a study linked to no thread, a done study with no date,
   a "where it stands" older than the newest result.
6. Someone opening the Lab for the first time learns what it is and how to steer it, without leaving the tab
   (§8).

## Non-goals

- Briefing or Telegram surfaces. They become possible, but this change doesn't add them.
- Changing how studies are run, pre-registered or written up.
- A new study-note format. The feed reads the fields notes already have and only adds two optional ones.
- Rewriting the existing timeline file format.

## Anti-goals (a failure even if it works)

- **A feed that depends on discipline.** If a result only appears once someone posts it, it has failed. That is
  the failure being fixed.
- **A confident summary that is stale.** "Where it stands" must always show its age and the count of newer
  results. An undated summary is worse than none.
- **Leaking private notes.** A study note the reader may not see never appears in the feed, not even its title.
- **App-only logic.** No feed assembly, date parsing or headline extraction in Swift.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | **The engine builds the feed.** `scout.lab` reads the linked study notes, the thread's answered questions, its Lab experiments and its timeline. It returns a merged, dated feed and the summary in `lab show` / `lab list`. | Touches engine and app. One source for every reader. Testable in Python. |
| B | The app builds the feed by reading study notes itself. | Faster and engine-free, but the logic lives only in the app. Runs and briefings can't see it, and frontmatter parsing is duplicated in Swift. |
| C | Sessions post each result with `lab timeline add`; the app reorders. | Cheapest, but relies on every session remembering. That is exactly how threads went stale. |

The owner picked A: "the engine should always be the underlying place where everything happens. The app is always
just optional on top."

## Design

### 1. Study notes join the Lab

A **study note** is a vault file under `knowledge-base/projects/*/research/` whose frontmatter `type` is
`lab-experiment`. Other types in those folders (`lab-prereg`, `lab-experiment-detail`,
`lab-experiment-amendments`, literature notes) are not results and are never feed items. A `lab-prereg` matters
only for "running now" (below).

- **Link:** a study belongs to the thread whose slug its frontmatter `thread:` names. The match is exact. Today
  many notes name a *project* slug instead. One project folder can feed more than one thread, so the link must
  live on the note, not be inferred from the folder. Fixing existing notes is a one-time vault edit (§7).
- **Date:** `completed`, else `date`, else `as_of`. Each is a `YYYY-MM-DD` or ISO datetime; YAML dates are
  accepted. A study with none of these is still listed, but sorts last and shows "undated".
- **Headline:** the optional frontmatter `headline:` (new; one sentence, at most 200 characters). Without it, the
  first non-empty body line after the H1, with Markdown emphasis, code ticks and links reduced to their text,
  cut at the first sentence end or 200 characters. Verdict lines like `**Pre-registered verdict: KILL (…)**`
  therefore come through as `Pre-registered verdict: KILL (…)`.
- **Verdict:** when that headline starts with `Pre-registered verdict:` or the frontmatter has `verdict:` (new,
  optional), the first word in it from `PASS`, `FAIL`, `KILL`, `MIXED` or `INCONCLUSIVE` becomes a separate
  `verdict` field. The app shows it as a tag.
- **Title:** the H1 text.
- **Scan cost:** one pass over `knowledge-base/projects/*/research/*.md`, frontmatter only for the type, link and
  date filter, full read only for the notes that match. Cached per call, not across calls.

### 2. The feed

`scout.lab.feed` (new module) builds a thread's feed from four sources, merged and sorted newest first:

| `kind` | Source | Date | Headline |
|---|---|---|---|
| `study` | linked study notes with `status: done` | as §1 | as §1 |
| `experiment` | the thread's own Lab experiments with status `done` | the note's `finished` (set by `lab experiment finish`), else the line's `when` | the experiment line's one-line summary, else the note's `## Result` first sentence |
| `question` | answered questions | the answer date on the line | the answer note's first sentence |
| `run` | timeline entries tagged `research run`, and `owner` entries that have a `**Found:**` bullet | the entry stamp | the `Found:` bullet's first sentence |

Timeline entries tagged `experiment` are *not* feed items on their own. They duplicate a study or Lab experiment
that is already there. Owner entries without a `Found:` bullet (approve, pause, close, reopen, veto) are status
changes, not results, and are left out. A `research run` entry stays in the feed even when its `Evidence:` cites
a study: it usually found other things too. Questions the owner dropped are not results and are left out.
_(Builder-check rulings, 2026-12-07.)_

Each item is `{kind, id, title, headline, verdict, date, ref}`. `ref` is the vault-relative path of the note, or
null for a question or timeline entry. `date` is an ISO date or datetime, or null when undated. The full list is
capped at 50, like the timeline.

**Running now** is a separate list, `in_progress`, from:

- linked study notes with `status: running`;
- a linked `lab-prereg` with `status: registered` whose `id` has no linked `lab-experiment` note with
  `status: done` in the same thread;
- the thread's Lab experiments with status `running` (with the detached-run detail `lab list` already computes).

Each item is `{kind, id, title, since, ref}`. `since` is the prereg's registration date or the note's `planned`.
`planned` studies are queued, not running, and are not listed. A study note with any status other than `done`,
`running` or `planned` (for example `abandoned`) is neither a result nor running, and is left out of both lists.
IDs are matched within one thread only. Two linked notes of the same type with the same `id` are a lint warning.
A prereg that has been "running" for more than 14 days is a lint warning ("registered 20 days ago, no result:
finished, abandoned, or still going?"), so one that was abandoned without a status change surfaces instead of
showing as running forever.

### 3. "Where it stands"

A new **optional** front-page section, `## Where it stands`, placed between `## Question` and
`## Current understanding`. It holds three to five lines of plain prose: what the thread now believes, for a
reader with a minute. `## Current understanding` stays as the cited detail below it.

_The owner chose this over dating the existing understanding and showing it on top (2026-12-07): understanding
sections run 10–15 cited lines, and the top of the page should read in a minute. The cost is a new heading and
the two-release rollout below._

- **Written by** a new run verb, `scoutctl lab standing set <slug> --file <tmp>`. It refuses more than 5
  non-empty lines or 800 characters. It writes the section and sets frontmatter `standing_as_of` to the run's
  stamp, both under the lab lock, as `understanding set` does today.
- **Age:** `lab show` returns `standing: {text, as_of, results_since}`. With no section, `standing` is null and
  the app shows nothing there.
- **Counting "since".** Most feed items carry only a date, so a plain date comparison either miscounts the result
  that prompted the rewrite or misses one landing later the same day. So `standing set` also records, in
  frontmatter `standing_covers`, the keys (`<kind>:<id>`) of the feed items dated on the stamp's own day.
  `results_since` = items dated after that day, plus same-day items not in `standing_covers`. When a same-day item
  and the stamp both carry a time, an item at or before the stamp does not count. Undated items never count.
- **Who writes it:** research runs, whenever they land a result or change the understanding
  (`plugin/phases/research/knowledge-integration.md` gains the step next to `understanding set`). That file is
  the only instruction change in this repo. The researcher-session and coordinator instructions live in the
  vault, and §7's one-time fix updates them. Nothing depends on them, though: the feed is complete without
  them, and the age line says when the summary has fallen behind.
- The parser treats the heading as optional: missing is not a problem, but out of order is.
- **Rollout.** An engine copy that doesn't know the heading flags it as unrecognised, and its write guard then
  refuses the thread. So the parser change ships in one release and `standing set` (plus the instruction step)
  in a later one, after the vault and every other engine copy on the machine have upgraded past the first.

### 4. JSON contract (additive; `schema_version` stays 1)

`lab show --json` gains:

```json
"standing": {"text": "...", "as_of": "2026-12-04T10:46", "results_since": 2},
"feed": [{"kind": "study", "id": "T3b", "title": "...", "headline": "...", "verdict": "KILL",
          "date": "2026-12-07", "ref": "knowledge-base/projects/p/research/x-T3b-....md"}],
"in_progress": [{"kind": "study", "id": "T4", "title": "...", "since": "2026-12-06", "ref": "..."}],
"private_results": 0
```

`lab list --json` gains, per thread:

```json
"latest": {"kind": "study", "id": "T3b", "headline": "...", "verdict": "KILL", "date": "2026-12-07"},
"in_progress": 1,
"standing_as_of": "2026-12-04T10:46",
"results_since_standing": 2
```

`latest` is null when the feed is empty. The app's decoders already ignore unknown keys, so an older app keeps
working against a newer engine. The contract fixtures (`tests/fixtures/contract/lab-list.json`,
`lab-thread.json`) gain these keys.

**Visibility.** For a reader who isn't full, a study note or Lab experiment note not labeled `normal` in the
reader's map is left out of `feed`, `in_progress` and `latest`, and counted in `private_results`. This follows the
rule `lab show` already applies to experiments (`summary.py`'s module docstring). Questions and timeline entries
belong to the thread page, which the reader can already see.

### 5. Lint

These checks read files outside `knowledge-base/lab/` and compare across threads, so they don't belong in the
per-file, commit-time lint. They run only in the whole-vault `scoutctl lab lint` pass (no file argument), and are
warnings, not errors: they never block a run or a commit. The research run's preflight runs that pass (added if it
doesn't already), so the gaps reach the session that can fix them. The staleness count also reaches the owner directly, through
`results_since_standing` in `lab list`.

- A `lab-experiment` study note whose `thread:` names no Lab thread. The warning names the note.
- A done study with none of `completed`, `date`, `as_of`.
- A thread whose "where it stands" has `results_since` > 0, or which has feed items but no "where it stands".
  The warning says how many results are newer.
- Duplicate study IDs within a thread, and preregs running over 14 days (§2).

### 6. App

`LabThreadView.page` puts two new sections first, after the header and problems: **Where it stands** (the prose,
with "written N days ago · M results since" in secondary text; hidden when `standing` is null) and **Latest
results** (the `in_progress` lines first with a running marker, then the newest 8 feed items, then an "N older"
disclosure). A feed item with a `ref` opens that note the way evidence links do today. The rest of the page keeps
its current order.

`LabRowView`'s second line becomes `Latest: <id> — <headline> · <relative date>` when `latest` is set, with the
current progress text as the fallback. The ⚗ and 💬 markers are unchanged.

### 7. One-time vault fix (not part of the engine)

After the engine ships, a vault session:

1. Rewrites each study note's `thread:` to the Lab slug it belongs to, using `lab lint`'s list. Where a project
   folder feeds two threads, the owner's coordinating session decides the split.
2. Rewrites the stamps of migration-back-filled timeline entries to the real date already quoted in each entry's
   text.
3. Writes a first "where it stands" for every active thread.

### 8. First-visit walkthrough (app)

_Added at the owner's request, 2026-12-07._ Today the Lab tab says only "No research threads yet…" in the list and
"Choose a thread to read it." in the right pane. Nothing says what a thread or a proposal is, or that commenting
is how the owner steers.

**Form: a stepped panel in the right pane.** The owner chose this over a coach-mark tour that points at live UI (it
needs a thread open and breaks when the layout moves) and over a single explainer card (reads as a note, not a
walkthrough).

```
HOW THE LAB WORKS                                    2 of 5
[ small drawing of the part this step is about ]
Scout proposes, you approve
Research runs suggest new threads under Needs you. Nothing is
researched until you approve it; reject what you don't want.
                       ● ● ○ ○ ○        [Back]  [Next]
                                     Don't show again
```

**When it shows.** In the right pane, whenever no thread is selected and the owner hasn't dismissed it. That
includes an empty Lab: a first visit with no threads yet opens on the panel. Choosing a thread replaces it, as
today, and doesn't count as dismissing. "Done" on the last step and "Don't show again" dismiss it for good (a
`UserDefaults` flag), in an empty Lab too: showing it again there would send the owner who just pressed Done
straight back to step 1. Once dismissed, the empty right pane shows today's "Choose a thread to read it." with a
"How the Lab works" link under it (in an empty Lab, only the link: the list already says there are no threads
yet), and the list header gains the same link; both bring the panel back from step 1.

**The five steps** (copy may be tightened, not changed in substance):

1. **What the Lab is.** Scout keeps a research thread for each question worth working on: the question, what it
   believes so far, its open questions and its evidence. It works on them in its research runs.
2. **Scout proposes, you approve.** Research runs suggest new threads under *Needs you*. Nothing is researched
   until you approve it; reject what you don't want, and close a thread when it's done.
3. **Read a thread in a minute.** *Where it stands* says what the thread believes now and how old that is.
   *Latest results* lists what finished and what's running, newest first (§6).
4. **Steer with comments.** Comment on a thread, a question or an experiment. Scout answers it in its next research
   run, before other work. 💬 marks a new reply.
5. **Experiments.** Worded from `lab list`'s `switches.experiments` (already in the JSON): when on, Scout may run
   small scripts to test a question, and ⚗ marks a thread with one planned or running; when off, Scout only
   reads and writes, and the step says experiments are off until the owner turns them on in Scout's run-broker
   config.

**Engine.** None beyond decoding `switches`, which `lab list` already sends. Explaining the app's own screen is
the app's job; the engine stays the source of every fact the panel states.

**Accessibility.** Back and Next work from the keyboard (⌘[ and ⌘]; not Return, which in a main-window pane
would fire from anywhere); VoiceOver reads "Step 2 of 5" and the step's title; the
step change respects Reduce Motion.

## Constraints

- No new dependencies. Python stdlib plus what `scout.lab` already uses. No git calls in the read path.
- The read model stays write-free (`summary.py`'s rule).
- Public repo: tests and fixtures use synthetic threads and studies only.
- `lab list` stays fast enough for the app's refresh. One frontmatter pass over the research folders per call.

## Left to the builder

- Module boundaries inside `scout.lab` (one `feed.py` is the suggestion), and whether `summary.py` calls it.
- Exact Markdown-to-text stripping for headlines, within §1's rules.
- SwiftUI layout details, row styling and the running marker's look.
- The walkthrough's step drawings: small static sketches built from the app's own design-system pieces, no
  screenshots.
- Test layout, following the existing `tests/lab/` structure.
