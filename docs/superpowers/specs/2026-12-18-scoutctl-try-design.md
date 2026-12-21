# `scoutctl try`: a first briefing from local data, before any connector

Status: design, approved approach (2026-12-18). Owner: Jordan.

## Why

Scout today shows a new user nothing until they have installed the plugin or the
Mac app, picked connectors, created a vault and waited for a scheduled run. The
first value is many minutes and several decisions away. A comparable tool reached
~2,100 GitHub stars in ten days on the strength of one line: install, run one
command, and see ranked ideas from your own files in seconds.

`scoutctl try` gives a new user something useful in about two minutes, with no
connectors: a sourced first briefing and the start of their knowledge base, made
only from what is already on their Mac. Success is a stranger going from the
README to "oh, that's actually my week" without connecting anything, and then
wanting to connect the rest.

## Goals

- One command, no connectors, no schedule, no setup questions: `scoutctl try`.
- **Local first.** A ranked, sourced list printed within ~15 s, computed with no
  model and nothing leaving the machine.
- **Then Claude.** A briefing written by Claude from short, redacted snippets, in
  Scout's action-items format, within ~2 minutes total.
- Every item cites where it came from (a file and line, a repo branch, a Claude
  Code session).
- The output **is the real Scout folder** (`~/Scout` by default): today's action
  items and a starter project page per project. `scoutctl setup` (and so the
  installer and the Mac app's vault step) finishes that folder instead of
  refusing it, asking for connectors and keeping what `try` wrote.
- It ends by pointing at connector setup, naming the gaps connectors would fill.
- A one-line install that runs it, with no PyPI account and no new repo:
  `uvx --from 'git+https://github.com/Raven-Scout/Scout@stable#subdirectory=plugin/engine' scoutctl try`.

## Non-goals (this PR)

- The Mac app step ("See what Scout finds" after the engine step). It is the
  natural follow-up and `--json` is shaped for it, but it is Swift work with its
  own review; this PR is engine + installer + setup.
- Publishing to PyPI, or creating a Homebrew tap. Both are written up, with a
  draft formula, in the PR description for Jordan to approve separately.
- Sources beyond the three below (Apple Notes, Reminders, Bear, org-mode, other
  agents' session stores). The source interface makes them easy to add later.
- Any change to scheduled runs, phases or SKILL.md.

## Anti-goals

- **Anything leaving the machine unredacted.** A key, token, password or email in
  the Claude payload is a failure even if the briefing is great.
- **Fabricated citations.** The model never writes a source; the engine attaches
  sources by item id (see "Claude step").
- **A slow or hanging first impression.** Hard time caps everywhere; a failed or
  missing Claude step degrades to the local briefing, never to an error.
- **Trampling an existing vault or folder.** `try` never writes into an installed
  vault or a non-empty folder it didn't create.
- **Startup regressions.** `scoutctl`'s cold start is pinned
  (`tests/perf/test_startup.py`); everything `try` needs is imported inside the
  command body.

## What the user sees

```
$ scoutctl try
Scout is reading what's already on this Mac: no connectors, nothing leaves it yet.

  Claude Code sessions   212 in the last 14 days, across 9 projects
  Git repos              6 committed to in the last 30 days · 41 new TODO/FIXME · 7 open branches
  Notes                  1 Obsidian vault, ~/notes · 63 open checkboxes / TODO lines

Top of your list (local ranking, 4.1 s)
  scout-plugin   ▸ "finish the uvx install path" (session, 2 h ago, asked 3×)
                 ▸ branch feat/onboarding-try, 4 commits ahead, untouched 2 days
                 ▸ TODO in engine/scout/cli.py:812: drop the legacy flag
  notes          ▸ [ ] book the dentist (Daily/2026-12-17.md:12)
  …

About to send 80 short, redacted snippets to Claude for your briefing (--local-only sends nothing; --dry-run shows them)…
  done in 48 s

✅ ~/Scout/action-items/action-items-2026-12-18.md      today's briefing
✅ ~/Scout/knowledge-base/projects/                       9 starter project pages

What Scout couldn't see: meetings, email, Slack, tickets.
Connect them and Scout keeps this current on a schedule:
  curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
  (already installed? scoutctl setup)
```

Flags: `--local-only` (no model), `--dry-run` (mine, redact and print exactly the
payload Claude would get; write nothing, call nothing), `--no-write` (print only),
`--vault PATH` (default: the same default `setup` uses), `--days N` (the session
window; repos always use 30 days and notes 60), `--json` (one machine-readable result document for the Mac app
follow-up; versioned with `schema_version`).

## Sources

All three run in parallel threads with a shared deadline; each is capped and
fails soft (a source that errors is reported as "skipped: <reason>" in the
summary, never fatal).

| Source | Where | What it extracts | Window / caps |
|---|---|---|---|
| Claude Code sessions | `~/.claude/projects/*/*.jsonl` via `scout.sessions.cli_home.transcript_paths` (honours `CLAUDE_CONFIG_DIR`) | Per session: project (recorded cwd, via `read_transcript_head`), the user's own prompts (strings only: no tool results, no `<command-…>`/`<local-command-…>`/`<system-reminder>` wrappers, no Scout runs per `derive.is_scout_run`), and how it ended (last assistant text + `LastTurn.kind`: ended on a question to the user = open thread) | mtime within `--days` (default 14). Head: first ≤20 user prompts; tail: last ≤256 KB. Skip subagent transcripts. Files are 14 GB on a heavy user's Mac, so nothing reads a whole file. |
| Git repos | Candidate roots: distinct repo roots of the session cwds above, plus `~/code`, `~/src`, `~/projects`, `~/dev`, `~/Developer`, `~/GitHub`, `~/repos`, `~/work` (depth ≤2) | `TODO`/`FIXME`/`XXX`/`HACK` lines **added** by the user (`git config user.email`) in the window (`git log --since --author -p -U0`, `+` lines only), with file:line resolved against HEAD where it still exists; local branches with commits in the window not merged into the default branch (ahead count, last commit age) | Repos with a commit in the last 30 days on any local branch: anyone's commit for a session's repo (agents commit under a bot identity, squash merges under a noreply address), the user's own for a repo found only in a code folder. A worktree is named after its main repo (`--git-common-dir`), and one repository counts once; ≤25 repos; per-repo subprocess timeout; ≤50 TODO lines per repo |
| Markdown notes | Obsidian vaults from `~/Library/Application Support/obsidian/obsidian.json`; `~/notes`, `~/Notes`, `~/Documents/Notes`; Claude memory (`~/.claude/CLAUDE.md`, `~/.claude/projects/*/memory/*.md`); `TODO.md`/`IDEAS.md`/`ROADMAP.md`/`BACKLOG.md`/`NEXT.md` at the roots of the repos above | Unchecked `- [ ]` boxes; lines starting `TODO:`/`Next:`/`Idea:`; items under `## Next`/`## Todo`/`## Ideas` headings; Obsidian `> [!todo]` callouts. Skip `archive`/`.trash`/`.obsidian`/`node_modules`/`templates` folders | Files modified in the last 60 days; ≤2,000 files, ≤1 MB each |

Never mined: the target vault itself (and any folder that is a Scout vault),
anything under a dot-folder other than `.claude`, and binary files.

Each source yields `Item(id, project, kind, text, source_ref, at, weight)`, where
`source_ref` is a display string (`repo/path.py:12`, `branch feat/x in repo`,
`session "<first prompt…>" · 2026-12-16`) plus a machine path.

## Local ranking

Group items by project (repo root name; Obsidian vault name; the session's repo
or cwd basename). Score = recency decay (half-life ~3 days) × kind weight
(open-ended session question > unmerged branch > new TODO > unchecked box) ×
repetition (the same ask across sessions, normalised-text match). Print the top
projects (≤6) with their top items (≤3 each). Deterministic for a fixed `now`,
so it is testable.

## Privacy: redaction before anything leaves

A new `first_run/redact.py`, applied **once to every item as it is read**, so it
covers everything downstream: the terminal list, the files written to the vault
(which setup's first commit puts in git), `--json`, `--dry-run` and the Claude
payload. Raw mined text never leaves the source readers. Built on
`scout.redact.redact_secrets` plus:

- **Named values.** After a word containing `pass`, `pwd`, `secret`, `token`, `key`,
  `auth`, `cookie` or `cred` (ordinary words such as `author` and `keyboard`
  aside) and an operator, a flag's space or an XML tag, everything from the value
  to the end of the text is masked. So are command options that take a password.
- **Known shapes.** Anthropic, OpenAI, GitHub, GitLab, AWS, Google, Stripe, npm,
  Hugging Face, Slack, SendGrid, Discord and Azure keys, JWTs, private-key blocks.
- **URLs.** Sign-in part, query string, fragment, key-like path parts and webhook
  addresses.
- **Personal details.** Emails, `user@host`, phone, card and social security
  numbers; the home path → `~`, other home folders → `/Users/<user>`, and the
  account name → `<user>`.
- **Long random-looking strings** → `[redacted]`.

An item whose kept text would hold a masked secret is **dropped whole**, so a
value whose edges were misjudged is never half shown. Input is cut to 2,048
characters before any pattern runs, so hostile text can't outlast the deadline.
Matching is by pattern and can miss some: the privacy text says so.

Snippets sent are ≤200 characters each, ≤80 items total. The payload is mined
text only: no file bodies, no tool output, no transcripts. `--dry-run` shows the
exact payload. A test corpus of planted secrets asserts none survive.

**Untrusted folders.** Git runs no program a repo's own config names (text filter,
external diff, signature check, file watcher, hooks) and fetches nothing, partial
clones included. `TODO.md`-style files count only in repos the user commits to.
Notes in a folder named Private or with `private: true` are left out, and links
out of a notes folder are not followed. Links are removed from Claude's words.

## Claude step

Reuse the existing no-tools, user-login call path from
`scout/action_items/retitle.py` (`model_env`, `model_argv`, `_stream_claude`):
`claude -p` with stream-json, `--tools ""`, `--setting-sources ""`, an empty MCP
config, no session persistence, the API-key/base-URL variables removed so it runs
on the user's own Claude login, and the call refused if the init message reports
an API key source. Factor those three into a small shared module (e.g.
`scout/oneshot_claude.py`) that both retitle and `try` import, keeping retitle's
behaviour and tests unchanged. Budget cap `$0.50`, timeout 120 s, model `sonnet`.

The model receives the redacted items as JSON (`id`, `project`, `kind`, `text`,
`age`) and returns JSON only:

```json
{"focus": [{"title": "...", "why": "...", "item_ids": ["s12", "g3"]}],
 "todo":  [{"title": "...", "body": "...", "item_ids": ["n7"]}],
 "watching": [{"title": "...", "item_ids": ["g9"]}],
 "projects": [{"project": "scout-plugin", "summary": "two sentences", "item_ids": ["..."]}]}
```

The engine validates it (unknown ids dropped; an entry left with no ids dropped;
lengths clamped), then renders the Markdown itself and attaches sources from the
ids. If `claude` is missing, not signed in, refuses, times out or returns
something unparseable, `try` says so in one line and writes the local briefing
instead (exit 0).

## What gets written (the real Scout folder)

Default target: the same vault default `scoutctl setup` uses. `try` writes only if
the target is missing, empty (Finder metadata aside), or was made by an earlier
`try` (marker present, not installed). An installed vault gets "You already have
Scout; this is a preview" and nothing is written. A non-Scout non-empty folder, or
one that can't be opened, is refused before anything is read or sent (exit 1).

Files:

- `action-items/action-items-YYYY-MM-DD.md`: the briefing, in the format of
  `plugin/phases/core/action-items.md` (`## 💡 Today's Focus` ≤5, `## 🟡 To Do`,
  `## 🟢 Watching`, `## 🪵 Run notes & connector availability` last). Task lines
  `- [ ] [#TAG] **Title** — body · → [[project]]` with a `- Refs:` sub-bullet
  listing the sources. Tags minted with the existing prefix helper. Must parse
  with `scout.action_items.parser` (asserted in tests).
- `knowledge-base/projects/<slug>/<slug>.md` per project: summary (Claude's, or a
  local one-liner), open threads, recent activity, sources; plus
  `knowledge-base/projects/projects.md` listing them. No `index.md` anywhere.
- `.scout-try.json` at the vault root: marker + provenance (`schema_version`,
  engine version, created_at, source counts, local_only). Not under
  `.scout-state/` (that would make the folder read as a vault/legacy vault).

**The items are real, so they are kept small** (Jordan, 2026-12-18). Once setup
finishes the folder, the daily file is the first day of the user's action items:
the carry-forward rule ("an open item never disappears silently") applies to
everything in it. So `try` writes at most 5 Today's Focus items and 10 To Do
items, every one evidenced in the last 7 days; everything else stays in the
printed local list and the project pages. Project pages are real projects the
scheduled runs track, with the ontology frontmatter project pages carry
(`type: project`, `status: active`, plus whatever `kb/schema.yaml` requires),
validated in tests against the packaged schema.

**Re-runs replace only `try`'s own, unedited files.** `.scout-try.json` records
every file `try` wrote with the SHA-256 of what it wrote. A re-run overwrites a
recorded file only if its current hash still matches; a file the user edited is
left alone and named in the output. Nothing is ever deleted (changed 2026-12-21
after review): a project missing from a run may only be out of its window or
behind a locked folder, so its page stays and stays in the index, and earlier
daily files stay too. What Claude wrote about a project is recorded in the marker
and kept until Claude writes something newer. If Claude can't be used and Claude
wrote today's file earlier, the folder is left as it is.

## Handing off to setup

- `bootstrap_auto.detect()`: a folder with `.scout-try.json` and neither
  `scout-config.yaml` nor `.scout-state/` → `INSTALL` with reason "finishing the
  folder `scoutctl try` started". (Today such a folder is `REFUSED`.)
- `bootstrap.install()`: unchanged except it removes `.scout-try.json` once the
  version stamp lands, so the initial git commit includes the seeded files and
  not the marker. Its seeds are already create-only, so `try`'s
  `projects/projects.md` and daily file survive.
- `setup_wizard.run_setup`: says "Found the Scout folder `scoutctl try` started;
  finishing it" and goes on to the usual questions (connectors included). The Mac
  app's vault step calls `bootstrap auto`, so it inherits the same behaviour.
- `install.sh`: before `exec scoutctl setup`, on a first install at a terminal
  (no arguments, no `SCOUT_DATA_DIR`, no `~/Scout`, no engine pointer), run
  `scoutctl try --from-installer` so the user sees their briefing before the
  connector questions. `SCOUT_SKIP_TRY=1` skips it (in `env_registry.py` and the
  generated environment reference).
- **The installer asks before anything is sent** (Jordan, 2026-12-20). `try`
  prints the local results, then every snippet Claude would get, then "Send these
  snippets to Claude for a first briefing? y/N". Its stdin is the terminal device,
  not the piped script. Enter, end of input, no terminal, or anything typed before
  the question means no: the local briefing is written and setup carries on.
  Ctrl-C sends and writes nothing, and setup still runs. Scan, question and send
  are one process, so what is shown is what is sent. Run by hand, `try` doesn't
  ask; it says it is about to send, and how not to.

## Privacy policy

`PRIVACY.md` says Scout sends Claude content "from the tools you connect". `try`
sends redacted snippets of local prompts, notes and code TODOs with no connector,
and the installer offers it on a first install. This PR adds a section to
`PRIVACY.md` saying what `try` reads, sends, removes and keeps, that removal is by
pattern and can miss some, and how to limit it. Flagged in the PR description for Jordan's
review (Jordan, 2026-12-18). The README gets the "Try it" section.

## Install paths (for the PR description)

1. **Shipped here:** `uvx --from 'git+https://github.com/Raven-Scout/Scout@stable#subdirectory=plugin/engine' scoutctl try`.
   Works because `try` uses only code inside the `scout` package (no
   `plugin/phases`, no `plugin/templates`). A test asserts the `first_run`
   package never resolves the plugin root. Verified by hand with `uvx --from
   <local checkout path>`. README gets a "Try it in two minutes" section.
2. **Proposed:** publish `scout-engine` to PyPI from the release flow →
   `uvx scout-engine try` (needs a second entry point or `--from`); name check,
   trusted publishing, `release.sh` step.
3. **Proposed:** `Raven-Scout/homebrew-tap` with a `scout` formula
   (`brew install raven-scout/tap/scout && scoutctl try`): a Python virtualenv
   formula pinned to the release tarball, depending on `python@3.12`; Claude Code
   stays a separate prerequisite for the Claude step. Draft formula in the PR.

## Approaches considered

- **Engine module behind `scoutctl try` (chosen).** Reuses the transcript
  readers, the user-login no-tools Claude call and the action-items format; one
  codebase; testable; works under `uvx`.
- **A Claude Code command that reads the files itself.** Rejected: Claude would
  see raw files, so nothing could be redacted first; slower, costlier, and it
  needs the plugin installed.
- **A separate fast binary (Rust/Go).** Rejected: a second codebase to keep in
  step with the engine's formats.
- Output to a preview folder that setup imports: rejected by Jordan in favour of
  the real Scout folder.

## Constraints

- Public repo: fixtures and test strings use the standard stand-ins (Alex,
  `PROJ-1234`, `example-org/<repo>`); no real paths or names.
- Tests are hermetic (`HOME` is a temp dir per test); fake `claude` via the
  existing runner seams; no test starts a model.
- Coverage floor 98%; changelog fragment in `plugin/changelog.d/`; new env var in
  `env_registry.py`; run tests under `scripts/build-lock.py`.
- Never run release or notarize scripts.

## Left to the builder

Module layout inside `scout/first_run/`, exact scoring constants, thread vs
sequential source execution (as long as the deadline holds), the exact terminal
wording (keep it plain), how `--json` is shaped beyond `schema_version`, and
whether `retitle`'s helpers move or are re-exported.
