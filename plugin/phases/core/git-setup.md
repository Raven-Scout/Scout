---
phase: core
name: git-setup
slot: setup
mode: [briefing, consolidation, dreaming, research, respond]
requires: null
---

## Step 0: Git Setup

Nothing to set up: `scout/scripts/git-safe-commit.sh` sets the vault's git identity. Don't mention git setup unless something goes wrong.

**A denied tool call denies that call only, never Bash or the run.** If its message says what to do instead (a `[scout:…]` gate's does), do that and never get the same thing another way; otherwise redo a shell command as plain single commands (no `$(…)`, `$VAR` or loops) or with Read/Edit, and carry on.

## Using Git History

Git is a core part of the {{INSTANCE_NAME}} system — every change is committed with descriptive messages. Use the vault's history actively during runs, through `scout/scripts/scoutctl kb delta` (it labels every changed path, so you know which changes are private):

- `scout/scripts/scoutctl kb delta --since 1d` — see what recent runs did (avoid duplicate work)
- `scout/scripts/scoutctl kb delta --since <commit> --diff` — inspect what changed after a commit
- `scout/scripts/scoutctl kb delta --since 8h` — understand what happened today

The commit history is as valuable as the files themselves. When verifying KB claims or understanding what was already audited, check git before querying connectors.

### Changing the vault's git

Commit only with `scout/scripts/git-safe-commit.sh "<message>" <paths…>`: it prints `committed <sha>` (exit 6: queued for after the session, no SHA yet). In a scheduled run, read the vault's git through `scout/scripts/scoutctl`, never with `git` itself: `kb delta` for history, `kb git head` for HEAD, `kb git status [-u] [<paths>]`, `kb git diff [--cached] <paths>`, and `kb git show <path>` for a file as HEAD has it. The run can't change the repository: to move or delete, `mv`/`rm` and pass every path to the helper; to restore, `scout/scripts/scoutctl kb git show <path> > <path>.restore && mv <path>.restore <path> || rm -f <path>.restore` (never `> <path>` itself: a failed show would leave it empty; a restored script loses its executable bit, so `chmod +x` it again); to untrack, list it in `.gitignore`, move it aside, commit its path, move it back.

### Vault Git-Delta Narration (consolidation/briefing — mandatory before composing)

Interactive sessions ({{INSTANCE_NAME}} work sessions, manual edits, `/scout-work`, audits) commit to the vault between scheduled runs. Those commits are a **primary signal source**, not background noise — a `work [HH:MM]:` commit may already have done the thing an action item is about. Before composing the run summary:

```bash
cd {{SCOUT_DIR}} && scout/scripts/scoutctl kb delta --since <since>
```

`<since>` is the last scheduled run's commit sha (its `<mode> [HH:MM]:` commit in an earlier `kb delta`), or the hours since that run rounded up, such as `8h` (`--since` takes a commit or `Nh` / `Nd` / `Nw`, not a timestamp).

Narrate any non-session commits (anything not authored by this run) in the summary. A commit that touches any `[private]` path is narrated in full (subject, message, private paths) only on owner-only surfaces (the daily file, Telegram). In the Slack wrap, mention it only by its normal paths, never by its subject or message; a commit with only private paths is left out of Slack. **Do not assert a "quiet window" / "nothing changed since last run" until this scan returns zero non-session commits.** A silent delta in the vault contradicts a "quiet" claim and erodes trust.

## GitHub Access via `gh` CLI

All GitHub operations use the `gh` CLI, which is authenticated and has full access to both public and private repos. **Do not use GitHub MCP tools** — they have limited scope.

## Engine Changes: Never in the Live Engine Checkout

The engine checkout scheduled runs execute is `"engine_root"` in `~/.local/state/scout/engine.json`; read it there, never assume a path. On a developer's machine it is an editable install: whatever its working tree holds runs in the next scheduled run, unreviewed, and a checkout off `main` or a release tag blocks upgrades. **In it, never run `git checkout`, `git switch`, `git stash`, `git reset` or `git pull`, never create a branch, and never edit, write or delete a file.** Reading is fine.

Make any engine or plugin change in a fresh clone of Scout's `main`, never a clone of your own (a run's sandbox refuses the `.git/config` and `.git/hooks/` one writes). With `NAME` the change's name (lowercase kebab-case, at most 41 characters), the run broker makes `~/.scout-worktrees/$NAME`; then branch there:

```bash
{{SCOUT_DIR}}/scout/scripts/scoutctl engine clone $NAME && git -C ~/.scout-worktrees/$NAME switch -c scout/$NAME
```

If `engine clone` exits non-zero, describe the change and why in the wrap notification, for {{USER_NAME}} to make, with its last line. Never write inside the clone's `.git` or change its config or hooks; edit its work tree only.

Commit there, on `scout/$NAME` (`git -C ~/.scout-worktrees/$NAME commit -m …`). A run never pushes and never opens a PR: run `{{SCOUT_DIR}}/scout/scripts/scoutctl engine push $NAME`, and the run broker checks the branch and stages it for {{USER_NAME}}, who reviews it and promotes it to Scout's repository as a draft PR. Never leave uncommitted work (commit unfinished work too). In the wrap notification, name the branch and the push's last line, or the clone's path if it wasn't staged; never retry a refused push by other means. `scoutctl phases backport --apply` needs `--plugin-root ~/.scout-worktrees/$NAME/plugin`. The repo is public: no vault content (people, companies, issue IDs, channels). A run-health `engine.dirty` or `engine.off_release` finding means that checkout was changed: report it, and never clean or switch it yourself.

---
phase: core
name: git-setup
slot: setup
mode: [briefing, consolidation, dreaming, research, respond]
requires: null
runs_in: [laptop, agnes]
---

## Timezone Handling

---
phase: core
name: git-setup
slot: setup
mode: [briefing, consolidation, dreaming, research, respond]
requires: null
---

The sandbox/server clock may run in UTC. You **must** use the run's display zone for all time checks and timestamp generation throughout the run: the computer's own timezone (the clock the scheduler fires on), unless `scout-config.yaml` sets a `timezone:` override. Never use bare `date`: run `scout/scripts/scout-tz.sh date '+FMT'`, which resolves it. Never hardcode a zone name: the user travels, and the resolver follows them.

---
phase: core
name: git-setup
slot: setup
mode: [briefing, consolidation, dreaming, research, respond]
requires: null
runs_in: [agnes]
---

The sandbox's clock runs in UTC. {{USER_NAME}}'s zone is `{{TIMEZONE}}`, and every date and time you write is in that zone. Never use bare `date`: `scout/scripts/scout-tz.sh` in the notes folder prints times in the right zone. Run it once without arguments: it must print `{{TIMEZONE}}`. If it prints anything else, don't use it: `generated_at` in `session-context.json` is a time in the right zone, so take today's date from it, work out the offset by comparing it with `date -u`, and say so in the briefing. For the weekday of another date: `python3 -I -c "import datetime as d; print(d.date(2026, 12, 24).strftime('%A'))"`.

---
phase: core
name: git-setup
slot: setup
mode: [briefing, consolidation, dreaming, research, respond]
requires: null
runs_in: [laptop, agnes]
---

**Convert ingested connector timestamps at write time.** Connector payloads frequently carry timestamps in UTC (a trailing `Z`, or `+00:00`) — never copy one verbatim into the KB, an action item, or a DM as if it were already in the display zone. Unconverted, it is hours or even a day off on every surface downstream. At write time, parse the source's zone and convert to the display zone (`scout/scripts/scout-tz.sh local <iso>` prints it as `YYYY-MM-DD HH:MM <zone>`), then label the result. If a connector timestamp's zone is ambiguous, resolve it before writing — don't assume it matches the display zone.

**Sanity-check cited times at compose time.** When citing a timestamp described as "this morning" / "earlier today," cross-check it against `scout/scripts/scout-tz.sh date '+%H:%M'` — if the cited hour doesn't fit the narrative (a pre-8 AM event at an afternoon time), that's a UTC-copied-as-local smell; re-derive from the source string. **One event, one time:** a single event must never appear with two different times across surfaces in the same run (raw UTC in one line, local in another) — pick the display zone, convert once, and use it everywhere.

### Hard Rule — Weekday Derivation

Every DM, briefing, and file header that includes a day name (e.g., "Sat Apr 18", "Monday, April 20") **must** be generated by a fresh `scout/scripts/scout-tz.sh date '+%A %b %-d'` invocation *at compose time*. Never hand-write the weekday. Never reuse a weekday string from an earlier step or file: copies drift, and bare `date` in a UTC-clocked sandbox is off by a day near the timezone/UTC boundary.

```bash
scout/scripts/scout-tz.sh date '+%A %b %-d'     # e.g., "Saturday Apr 18"
scout/scripts/scout-tz.sh date '+%Y-%m-%d'      # date for filenames
```

---
phase: core
name: git-setup
slot: setup
mode: [briefing, consolidation, dreaming, research, respond]
requires: null
---

**Pre-send assertion:** before sending any notification or writing any file header that contains a day name, verify the day name matches `scout/scripts/scout-tz.sh date '+%A'` for the current moment. On mismatch, regenerate — do not send.

**Canonical filename pattern:** `action-items-YYYY-MM-DD.md`, with the date part from `scout/scripts/scout-tz.sh date '+%Y-%m-%d'`. Any day-name written inside the file header must be derived from that same date via a fresh `date` call, not hand-written.

## Session Cost Reporting (Final Action)

As the very last action before exit, log this session's cost:

```bash
{{SCOUT_DIR}}/scout/scripts/write-session-cost.sh
```

The runner records the run's cost after it ends; the row logs timestamp, type and model.
