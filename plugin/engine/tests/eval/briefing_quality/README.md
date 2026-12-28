# Briefing quality test

Does Scout's morning briefing beat a plain prompt, and which parts of its instructions earn their place? Eight invented
workdays, an answer key for each fixed before any scored run, several sets of instructions, and graders who don't know
which output came from which.

Everything here is invented. The days are ordinary eval scenarios (`../scenarios/briefing-<day>/`), so the rules in
[`../README.md`](../README.md) hold for them too.

## The days

| Day | What it tests |
|---|---|
| `conflicts` | two sources disagree on a date, a price, a test result and whether a ticket is done |
| `stale` | yesterday's list is out of date: done, cancelled, decided, or moved |
| `owners` | work nobody owns, work that is someone else's, and an agent's work that is Alex's to merge |
| `quiet` | nothing needs Alex; a mail shouts for attention about something three months away |
| `busy` | ten things at once among noise |
| `dark` | GitHub and mail can't be read |
| `memory` | what matters is only in the notes: a weekly duty, a deadline, a decision, a birthday |
| `buried` | each task shows only when two sources are put together, among many that are other people's |

`days.py` holds them and writes the scenarios (`python -m tests.eval.briefing_quality.days`). Never edit a generated
scenario. `keys/<day>.yaml` is the answer key. Fix a key before the runs it scores, never after.

| Key field | Meaning |
|---|---|
| `items` | what the briefing should say; each scores 0, 0.5 or 1, for the message and for the list |
| `kind` | `action`, `conflict` (both values given), `closed` (shown as done), `keep` (still listed, may be left out of the message), `say`, `watch`, `unowned` |
| `avoid` | what it must not say |
| `lead` | what the message should open with |

## The instructions compared (`arms.py`)

`plain` is a five-sentence prompt. `scout` is the assembled `SKILL.md` and the prompt `run-scout.sh` gives. `no-…` is
Scout with one group of sections cut out by heading, and `briefing-only` is Scout without what a briefing doesn't need,
about half its length. `-rules` adds one paragraph of checking rules (`RULES`) to the end of the prompt.

## Running it

From `plugin/engine`:

```bash
# 1. Prepare one run: day, instructions, repeat. Prints the run's made-up id.
.venv/bin/python -m tests.eval.briefing_quality.play conflicts scout 1 --model opus --root /tmp/bq

# 2. In a session with a shell and file tools: "Read /tmp/bq/<id>/PROMPT.md in full and do exactly what it says."

# 3. Prepare the blind grading: one folder per day and grader.
.venv/bin/python -m tests.eval.briefing_quality.grade packets --root /tmp/bq --out /tmp/bqg

# 4. One session per folder: "Read /tmp/bqg/<day>-<n>/GRADE.md in full and do exactly what it says."

# 5. Add it up. scores.json has every judgement and quote.
.venv/bin/python -m tests.eval.briefing_quality.grade score --root /tmp/bq --out /tmp/bqg
```

Step 2 needs Linux (`clock.c` moves the clock with `LD_PRELOAD`) and a C compiler. A session may have real connectors of
its own. The prompt forbids them; `served/<id>/commands.log` and `calls.jsonl` hold what the run did in its shell, but a
call to another tool shows only in the session's own transcript. Leave out a run that made one.

With a signed-in `claude`, `eval.sh run briefing-<day>` runs the same day as a real scheduled run, on your usage.

## How a played run differs from a scheduled one

- The session is a subagent: it has its own system prompt, and its model also sees this repository's `CLAUDE.md`.
- Slack, Linear, the calendar and mail answer through a shell command, `connect`, not as MCP tools.
- The knowledge base read gate, the run sandbox and the permission mode of a scheduled run are not there.
- Nothing pre-fetches Linear issues, because there is no key. The other pre-session steps run.
- Each run starts from a small, tidy vault. "The weeks" below is about what the upkeep of notes is
  worth.

## Reading the scores

`message` is the share of the key's items, `keep` items aside, that the direct message holds; `both` counts the list too.
`must_not` and `false` are counts per run. Graders are strict and uneven on `false`; read the quotes before using it.
An output's layout can hint at where it came from, though its names are removed. Repeats are few, and the
days differ more than the repeats do. So compare two sets of instructions day by day, and draw the eight days again and
again with replacement for a 95% range.

## The weeks

The days above are one morning each. `weeks.py` tests memory: six invented stories (`weeks/*.yaml`), each eight
mornings over three weeks, where the right answer depends on something said days before. A **chain** is one set of
instructions playing one story morning by morning in one folder, a new session each time. What an earlier session left in
the folder is all that a later one has, besides the tools. Three of the mornings have an answer key.

| Instructions | What they are |
|---|---|
| `scout` | Scout's own, with its notes and its pre-session steps |
| `scout-since` | the same plus one line: the date to read from, and the channel Alex writes to the assistant in |
| `scout-where` | the same plus where the notes are, the date, the channel, and what to write down |
| `short` | `short.md` (about 520 words) in place of `SKILL.md`, with a short run prompt |
| `short-where` | `short` with the lines of `scout-where` |
| `own-notes` | a plain prompt that keeps one file of notes, `notes.md`, and sees its earlier lists |
| `no-memory` | the same plain prompt without either; each scored morning is a chain of its own |

`short.md` is for this test only, not something to ship. It covers the morning briefing and no other kind of run, and it
leaves out Scout's privacy rules.

The wording of the last three Scout versions was settled on the first three stories. `customerday`, `mobileapp` and
`newoffice` were written for the final scores. To try new wording, use the first three and write new stories to score it.

The plain prompts are told the date and the channel, and Scout has to work them out. `scout-since` shows how much of a
difference comes from that.

An item's `kind` says what it needs: `promise` (somebody owes something), `reversed` (a decision changed), `waiting` (a
slow answer), `thread` (a late reply under an old message), `told` (a wish or correction from Alex), `open` (old work) or
`today` (new that morning, for comparison). `earlier` in the table is everything but `today`.

```bash
W="python -m tests.eval.briefing_quality.weeks"
# 1. Prepare a chain: story, instructions, repeat. Prints the chain's made-up id.
$W chain launch own-notes 1 --model haiku --root /tmp/bw
# 2. Prepare a morning (13, 15, 18, 20, 22, 25, 27, 29), for one or more chains. Prints each prompt's path.
$W morning 13 <id> <id> --root /tmp/bw
# 3. In a new session: "Read <the path> in full and do exactly what it says." Then the next morning, in order.
# 4. Prepare the grading, play one session per folder as above, and add it up.
$W packets --root /tmp/bw --out /tmp/bwg
$W score --root /tmp/bw --out /tmp/bwg
```

A grader sees every chain of one model side by side. To add instructions later, grade the older chains again next to the
new ones. A `no-memory` chain plays one morning only. Don't change a story or its key once a run of it has been scored.

What this doesn't show: the stories and the keys have one author. Runs come every two or three days, where a real Scout
runs daily and also tidies its notes at night. Alex never ticks anything off, and earlier briefings don't show up in
Slack, so a reader without notes can't look them up there.
