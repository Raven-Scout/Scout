# KB page usage: who reads which pages, and who should have

Status: draft for Jordan's approval, 2026-11-24. Calls marked *(Claude's call)*
were made while writing this up and are open to change.

## Why

The knowledge base is only worth keeping if the sessions that need a page
actually read it. Today nobody can tell whether they do. The owner wants to
check that important pages are being referenced properly, and to see, for any
page, how often it was read and why.

"Properly" here means: when a session works on a project, it read that project's
page. A page that is read a lot is not the concern; a session that worked on a
project blind is.

## What exists today

- **`.scout-logs/kb-reads.jsonl`** (`scout/kb/read_log.py`, #453 §7.4) logs every
  non-owner `scoutctl kb` call and labelled raw `Read`, but by design holds counts
  and an argument hash, never a path. It cannot say which page was read, and it
  skips owner reads entirely. It stays as it is.
- **The front-page-reads hook** (`scout/hooks/front_page_reads.py`) scans a
  session's transcript, and its subagents' transcripts, to tell whether a run
  touched a project's `knowledge/` notes before editing its front page. It warns
  at the moment of the edit and records nothing. Its matching is close to, but not
  the same as, what this design needs (see "What counts as a read").
- **The sessions index** (`scout/sessions/`, Agent Sessions plans 1 and 1b) parses
  top-level Claude Code transcripts (`~/.claude/projects/*/*.jsonl`) for sessions
  active within `transcript_window_days` (default 14), in one forward pass
  checkpointed so a growing transcript is re-read only from where the last build
  stopped (`sessions-transcripts.cache.json`, cache version 2). It knows each
  session's origin cwd, its repo (`resolve_project_key`, worktrees resolved to the
  main repo) and whether it is a Scout run (`is_scout_run`). Its `files_touched`
  is only the ten alphabetically smallest `file_path` values, reads included, so
  it cannot tell what a session wrote. It is built by consolidation runs
  (`scripts/cc-session-cache.sh`), by the owner by hand, and by the Mac app on its
  own heartbeat (every 30 s while the Sessions page is visible, every 5 min
  otherwise; `SessionIndexService.swift`), whatever the `claude_sessions`
  connector setting.
- **Session-reliance** (`scout/changes/reliance.py`) records, per owner session,
  which Scout surfaces it used, never the path. It answers a different question
  (does the owner rely on Scout at all) and is untouched.

A feasibility probe over the last 30 days of transcripts (2,375 files including
subagents) found about 5,300 KB page reads across 528 pages; about 4,900 of them
had a recoverable reason (a Bash `description`, or the assistant text just
before the call). Transcripts on the owner's machine go back about four months.

## Goals

1. **Flag misses.** A miss is a session that worked on a project without reading
   that project's important page. Misses are the report's headline.
2. **Flag important pages nobody read** in the period.
3. **Show any page's reads**: how many, how many distinct sessions, which kind of
   session (a run and its mode, or an owner session and its repo), when, and the
   reason, on request.
4. **Cheap enough for runs to use.** A scheduled run may call the report (reader
   `autonomous`), e.g. a nightly dreaming run checking for misses. Building on the
   sessions index keeps a repeat call to seconds, not a full transcript scan.
5. **History.** A one-time backfill reaches back as far as the transcripts do,
   and the ledger keeps it.

## Non-goals

- **Telling the owner proactively.** No briefing line, DM or phase rule in v1. A
  phase that acts on misses is a follow-up once the owner trusts the report (it
  will need an eval seed, per `plugin/CLAUDE.md`).
- **App screens.** v1 ships the terminal report and a versioned `--json`; the
  app's byte copy of the contract fixture lands with its first client, as the
  changes map did.
- **Judging reasons.** Reasons are shown as recorded; the report never grades
  whether a read was for a good reason.
- **Search hits.** A page that only appeared in `kb search` results was not read.
  v1 counts reads only.

## Anti-goals

- **A wall of noise.** If every consolidation run shows up as a dozen misses for
  routine edits, the owner stops reading it. Misses are grouped (per project, per
  session kind) and the period summary leads.
- **Counting reads that aren't of this vault.** Fixtures, eval vaults, delegate
  mirrors and templates all contain `knowledge-base/` paths; none of them count.
- **Leaking to readers outside the owner's own sessions.** A `delegate:<id>` or
  `agent:*` reader learns nothing from this report.
- **A second scanner.** No new pass over `~/.claude/projects` beyond the sessions
  index's own walk (and the one-time backfill walk).
- **Hot-path cost.** Nothing new runs per tool call.

## Approaches considered

- **A. Extend the sessions index (chosen).** The index's forward pass also
  extracts KB reads and project writes; each build appends new rows to a ledger in
  `.scout-cache/` that outlives the index's 14-day window. Fast on repeat calls
  (only new transcript lines are read), reuses a parser that already works, and
  runs and the app already build it. Costs: either the transcript cache version
  bumps (every transcript in the window re-parsed once after upgrade) or, as the
  plan chose, the extractor keeps its own checkpoints and re-reads appended bytes
  in the same build; older history
  needs a one-time backfill with its own file walk; it changes a module runs and
  the app depend on, and adds work to the app's index heartbeat.
- **B. Fresh scan per call.** The probe turned into a command. Simple and
  self-contained, with history as deep as the transcripts, but every call reads
  roughly 700 MB for 30 days. Fine for the owner once in a while, too slow for a
  nightly run, and history disappears with Claude Code's transcript cleanup.
- **C. A PostToolUse hook logging each read live.** Most exact, and could catch
  search hits, but starts with no history, adds work to every tool call in every
  session, duplicates the transcripts, and means reopening the path-free rule on
  `kb-reads.jsonl` or adding a second log beside it.

The owner chose A: it is the only one where a run checking for misses each
night stays cheap.

## Design

### Permission

The owner has ruled that Scout runs reading the owner's coding-session transcripts is
fine (2026-11-24), and the sessions index already does it on every build. The
ledger is filled by every index build, whoever starts it (a run, the owner, the
app), with no separate consent and no connector check *(Claude's call: the app
builds the index regardless of the connector, so a connector gate would only make
the ledger fill unpredictably)*. The changes map's out-of-vault consent
(`scoutctl engagement consent`) governs the changes map's engagement numbers only
and is not consulted.

### Which sessions are in scope

Every session the index sees, plus its subagent transcripts
(`<session dir>/subagents/*.jsonl`, attributed to the parent session; the index
does not read these today), classified as:

- **`run:<mode>`**: `is_scout_run` is true. Mode matches the `scout_mode` values
  `kb-reads.jsonl` uses.
- **`owner:<repo folder name>`**: any other session whose reader is the owner,
  inside the vault or not.

Excluded *(Claude's call)*:

- sessions whose origin cwd is an eval-harness vault, a delegate or agent mirror
  or sandbox (e.g. under `~/.scout-worktrees`), or a temp dir;
- delegate and agent sessions (`SCOUT_READER` other than `owner`, where the
  transcript shows it);
- Scout-spawned `claude -p` helpers that are not runs. They are counted as part
  of the run that spawned them when the index can link them, and dropped
  otherwise.

### What counts as a read

A read counts only when its path resolves inside the installed vault or the same
folder in one of its git worktrees (`scout.changes.vault.installed_vault`,
`vault_roots`), and is a KB note there (`scout.kb.raw_read.is_kb_note_path` on the
vault-relative path) *(Claude's call)*. Relative paths resolve against the
session's cwd at that point; `kb ... --repo <path>` resolves against `--repo`. The
recorded page is the vault-relative path, so a read in a vault worktree counts as
a read of the vault's page.

The calls that count:

- a `Read` of such a path;
- a Bash call running `kb read|entity|related` (any wrapper path, as
  `front_page_reads` matches `\bkb\s+…`) whose command names such a path. Results
  are not parsed in v1, except as the builder chooses for `entity`/`resolve`.

`Write`/`Edit`/`MultiEdit` are not reads here (they are work, below). `kb search`
and `kb query` are not reads. So the matching differs from `front_page_reads`
(which counts writes and searches as touching a note, and matches on results
too); the builder should parameterise one shared matcher rather than fork it.

Each read is recorded with: page, timestamp, session id, tool-use id, whether it
came from a subagent, and a **reason**: the Bash `description` when there is one,
else the last assistant text before the call, else, for a subagent read, the
parent `Agent` call's `description`; trimmed to one line of at most 200
characters. A read with none of these has a null reason.

### What counts as working on a project

A session worked on project `x` when any of:

- **it wrote under the project**: a `Write`/`Edit`/`MultiEdit` of any file under
  `<projects_dir>/x/` (resolved the same way as reads), or of an
  `action-items/context/` file that links the project's page. This needs new
  extraction and new checkpoint state in the index's pass, so tail parses keep
  working; `files_touched` cannot serve.
- **its repo is linked to the project**: the session's repo
  (`resolve_project_key`) matches the project by
  - the repo folder name equal, after lowercasing and treating `-`, `_` and
    spaces alike, to the project's slug, `name`, or one of its `aliases`; or
  - the project's existing optional `repo` field *(Claude's call: reuse the field
    the schema already has instead of adding `repos:`)*, widened to accept a
    string or a list, each a folder name or a `~`-relative path. It adds to the
    name match; `repo: []` turns the name match off for that project.

A session can work on several projects (a consolidation run usually does). The
vault itself is not a linked repo of any project.

### What counts as a miss

For each (session, project) where the session worked on the project and the
project's page is important: a miss when the session never read the front page
at any point in the session (before or after the work: the question is whether
it was consulted, not ordering). Reading only notes under the project's
`knowledge/` folder is still a miss, shown as "read notes, not the page".

### Important pages

A KB page is important when either:

- it is a project front page (`<projects_dir>/<x>/<x>.md`, `kb_structure.projects_dir`)
  whose front matter has `priority: "🔴"` or `priority: "🟡"`; or
- its front matter has `important: true`.

`important: false` on a front page opts it out. On the owner's vault today this
gives 15 of 25 front pages.

Schema *(Claude's call)*: `important` is added to the engine's
`scout/kb/schema.yaml` as an optional field on every entity type (the schema has
no all-types section; the builder may add one if lint supports it), and the
project type's `repo` is documented as string-or-list. `/scout-update` carries the
engine schema into the vault's `knowledge-base/ontology/schema.yaml` as it does
today. Lint must not warn on `important` on a `knowledge/` note that is not an
entity.

### The ledger

`.scout-cache/kb-usage.jsonl`, append-only, written by the index build after it
parses new transcript lines and before it writes the transcript cache, so a crash
re-parses and re-appends rather than losing rows. Two row kinds: a **read** (the
fields above) and a **work link** (session id, project, how: `wrote` with the
written paths under the project, or `repo` with the repo folder name). Every row
also carries the session kind and, for owner sessions, the repo folder name.
Session ids are in clear (the sessions index already holds them). Mode 0600, local
cache, never committed.

Several processes may build the index at once (the app's heartbeat and a run).
Appends are one `O_APPEND` write per line (`scout.safe_write.open_append`, as
`read_log` does), and readers deduplicate by (session id, tool-use id) for reads
and (session id, project, how) for work links, keeping the first. A re-parse after
a cache bump or a backfill therefore never double-counts.

Retention *(Claude's call)*: one year. Compaction drops older rows and duplicates;
backfill reaches as far as the transcripts do, up to that year. At the probe's
rate this is roughly 65,000 read rows a year, well under 20 MB.

### The command

`scoutctl kb usage [--since 30d] [--page <path>] [--json] [--no-refresh] [--backfill]`

- Refreshes the index incrementally first (the same build `session index` runs),
  unless `--no-refresh`.
- **Default output**, in this order:
  1. a one-paragraph period summary (sessions seen, reads, misses, important pages
     unread);
  2. **misses**, grouped by project, each group naming the sessions (kind, date,
     what it did: wrote which files, or worked in which repo);
  3. **important pages unread** in the period;
  4. a table of important pages: reads, distinct sessions, last read, split by run
     vs owner sessions.
- `--page <path>` lists that page's reads newest first with session kind, date and
  reason. Works for any page, important or not.
- `--json`: a versioned document (`schema_version`), the same content,
  vault-relative KB paths only (written paths outside the vault are shown as the
  repo folder name plus a repo-relative path). Its canonical contract fixture is
  generated under `engine/tests/fixtures/contract/` with `SCOUT_REGEN_CONTRACT=1`
  like the others; the app copy and `contract.yml` comparison land with the first
  app client.
- `--backfill` walks transcripts the index window skips (top-level and subagent),
  parses each once for reads and work links, appends to the ledger, and reports
  how far back it reached. It does not touch the index's transcript cache.

### Readers

- **`owner` and `autonomous`** see everything: every page they can see in `kb
  read`, every session, repo names, written paths and reasons. This follows the
  owner's ruling that runs may read the owner's coding sessions *(Claude's call to give
  `autonomous` the full detail, not counts only)*. A page `autonomous` cannot see
  is dropped from every section, including the counts behind the summary, using
  the labels `front_page_reads` uses.
- **`elsewhere`, `delegate:<id>` and `agent:*`** are refused with exit 2 and a
  one-line reason *(Claude's call)*: the report is about the owner's own sessions,
  and filtering reasons and repo names safely for them is not worth it in v1.
- The command's own call is logged to `kb-reads.jsonl` like any other non-owner
  `kb` call.

## Left to the builder

- How the index exposes reads and work links to the ledger (new fields on
  `TranscriptInfo` and the checkpoint, or a side output of the pass), and the
  transcript cache version bump.
- Keeping the extra work in the index pass cheap enough for the app's 30-second
  heartbeat (byte pre-filters, as the pass already uses).
- The `entity`/`resolve` result-matching extent beyond command-named paths.
- How a non-run Scout helper is linked to its run, if at all.
- Compaction timing for the ledger.
- Terminal formatting, colours and truncation widths.
- Where run mode comes from for a run session (its first prompt, its title, or
  the run ledger), as long as it matches `kb-reads.jsonl`'s `scout_mode` values.
