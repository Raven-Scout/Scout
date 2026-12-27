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
- Each run starts from a small, tidy vault. Nothing here measures what Scout's upkeep of the notes is worth after weeks.

## Reading the scores

`message` is the share of the key's items, `keep` items aside, that the direct message holds; `both` counts the list too.
`must_not` and `false` are counts per run. Graders are strict and uneven on `false`; read the quotes before using it.
An output's layout can hint at where it came from, though its names are removed. Repeats are few: treat a difference
under about 0.1 as none.
