# Scout

> **The autonomous daily briefing that cross-checks all your work tools — so nothing falls through the cracks, and you can trust what it surfaces.**

<p align="center">
  <img src="../docs/assets/scout-replay.svg" alt="Replay of a real Scout run: it reads GitHub, Linear, Slack, Calendar and Gmail, writes four cited knowledge-base bullets, each citing one source, sends a 200,000 versus 100,000 row-cap conflict to the review queue as contradicted, updates the action items and commits" width="100%">
  <br><sub>A real run, sped up: Claude Code on a demo vault of invented data, with its connectors stubbed.</sub>
</p>

Scout runs unattended as scheduled [Claude Code](https://claude.com/claude-code) sessions. It reads Slack, Calendar, Gmail, Linear, GitHub, and meeting transcripts; cross-checks every finding against the others; and each morning hands you a short list of what actually needs you, with a note behind each item that says where it came from. What you get is a persistent, interlinked knowledge base you can browse in Obsidian, and a daily action list you can trust *because you can see its work*.

You shouldn't have to manually reconcile what happened across seven tools yesterday, what's still pending from last week, or what changed while you were in meetings. Scout does it — and when your tools disagree, it records both sides and asks you instead of quietly picking one.

## Why Scout is different

Readable-markdown memory, scheduled runs, and a self-improvement loop are table stakes now — every serious agent has them. Scout's difference is what it does *before* it tells you anything:

- **It cross-checks.** No single tool is treated as the truth. A calendar invite is verified against the transcript; a Linear ticket against the PR; an email against Slack. Claims only one source supports are flagged, not asserted.
- **It shows its confidence.** Knowledge-base claims carry a marker — none when 2+ sources agree, otherwise `single-source`, `unverified`, `stale`, `contradicted`, or `speculative` — so you know how much weight to give them.
- **It's structured, not just stored.** A formal knowledge graph — typed people, projects, tasks, and relationships you can actually query — not a flat pile of notes.
- **It surfaces disagreement.** When your sources conflict, that contradiction *is* the signal. Scout records both sides in the knowledge base and puts the question in your review queue instead of guessing which is right.

Most assistants summarize. Scout corroborates — and that's the difference between output you skim and output you act on.

## Scout runs — and improves — itself

Most "AI memory" tools are static: they store what you tell them and answer when asked. Scout is the opposite — a system that operates and improves *on its own*, between your check-ins. It also keeps a log of its mistakes, so you can see what it gets wrong. That log doesn't show yet that it makes fewer: [the published figures](https://raven-scout.github.io/Scout/writing/mistake-log-analysis.html) say its own reviews caught 83% of the logged mistakes in October 2026, that the author caught 9 of the 13 logged in November up to the 22nd, and that about a third of its fixes didn't hold.

### It keeps a model of its own mistakes

When Scout gets something wrong and you flag it (a 👎 or a one-line correction on its summary), it records a numbered **mistake pattern**: the error type, the root cause, and the fix. Patterns track recurrence — and if one marked "fixed" happens again, it's flagged as a **regression** so it can't quietly rot. The fix is written back into Scout's own instructions, and Scout watches whether the mistake comes back. (The author's log held 301 entries at the end of 2026.)

### It rewrites its own instructions — in the open

Scout doesn't wait for a maintainer to ship an update. Its nightly **Dreaming** session edits its own skill files directly, larger changes included. Changes go live at once. For the ones a run makes, Scout compares how much you engage with it in the two weeks before and after, and shows the result in the Mac app's **Changes** tab, where you can undo them. Scout is told to wait for your OK, in the same tab, before a governance change (one to what it may do on its own), and flags one made without it. Every change is a separate git commit you can read and `git revert` — so the safety model is *transparency + reversibility*, not a checkpoint on every step. (Scout once proposed retiring its own approval gate because it was causing missed-update regressions; the author reviewed the proposal and approved it.)

### It drives its own roadmap

Scout keeps a **Wishlist** of improvements and works it down on its own — picking an item each evening, implementing it, shipping it, marking it done. Features Scout has built *for itself* this way include a native macOS Control Center app, a terminal action-items UI, and the Research session type. You aren't the only one filing feature requests.

### It goes and finds what it's missing

The **Research Lab** lets Scout expand its own knowledge between briefings — working research threads you approve, answering your comments on them, proposing new threads where entities are stale or thin, then digging via web search, docs, and your tools. Leave a note anywhere in the vault (an inline `//==<< … >>==//` comment) and the next run picks it up and prioritizes it.

### It tells you what it can't settle

Scout can't see everything from your tools. When two sources disagree, or a claim needs you to confirm it, the question goes into your **review queue**, and the morning summary says how many are waiting.

### It refuses to guess about people

The most dangerous edit a knowledge system can make is mistaking one person for another. Scout is told never to merge, split, or rename a person on a single source — uncertain claims go to a **review queue** for you to confirm, rather than silently corrupting the graph.

Underneath all of it: **everything is git.** A knowledge graph of typed people, projects and tasks, with its history in git: `briefing […]`, `consolidation […]`, `dreaming […]`, `research […]`. A run may make several commits, or none when nothing changed. The history *is* the system's memory of its own evolution: you can trace exactly what Scout changed, when, and why, and undo any of it.

## Install

**The primary install is Scout.app** (starting with Scout 0.16): [download `Scout.dmg`](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg), open it, and onboarding installs the engine, registers it with Claude Code and creates your vault — see the [repo README](../README.md#quick-start). The steps below are the **no-app path**: the plugin and engine from the terminal.

### Before you start

| You need | Why | How |
|---|---|---|
| **A Mac** (the [Mac app](https://github.com/Raven-Scout/Scout) needs macOS 15.7 or later; Linux works for the engine; there is no Windows version, but see [WSL 2](https://github.com/Raven-Scout/Scout/blob/main/docs/windows-wsl.md), not used day to day yet) | Scheduled runs use launchd on a Mac and cron on Linux; the Mac app is macOS-only | On Linux, install cron if there is no `crontab` command (Debian, Ubuntu: `sudo apt install cron`; Fedora, Arch: the `cronie` package) and make sure its service is running |
| **A paid Claude plan** — Max recommended | Every run is a Claude Code session, on Opus unless you pick another model (~$2.50–$5 each by Scout's estimate; ~8 scheduled runs on a weekday, plus a few extra when the budget allows) | [claude.com/pricing](https://claude.com/pricing) |
| **Claude Code, installed and signed in** | Scout runs as headless `claude -p` sessions under your login | [Install Claude Code](https://docs.claude.com/claude-code), then run `claude` once in Terminal to sign in |
| **Your tools connected on claude.ai** | Scout reads Slack, Gmail, Calendar, Linear, Granola, Drive through claude.ai connectors | [claude.ai/settings/connectors](https://claude.ai/settings/connectors) — turn on the ones you use |
| **Slack (strongly recommended)** | Scout's daily summary arrives as a Slack DM, and Scout learns from your 👍/👎 on it. Without Slack you still get the files, the Mac app, a desktop notice when a briefing is ready, `scoutctl feedback` to say what was useful, and, if you set it up, [Telegram](engine/scout/docs/connectors/telegram-setup.md) summaries | Connect Slack at the link above |
| *GitHub CLI (optional)* | PR / review-request tracking | Install [`gh`](https://cli.github.com) (on a Mac with Homebrew, `brew install gh`), then `gh auth login` |
| *Your computer awake at run times* | Nothing runs while it sleeps (a Mac with its lid closed, say); when it wakes, the latest run of each kind catches up if it was due in the last few hours, and the rest are skipped | Optional, on a Mac: `scoutctl schedule install-wake-schedule` (on AC power) |

You do **not** need Homebrew or Python — the installer gets everything else (including a private Python for the engine, via [uv](https://docs.astral.sh/uv)). On a brand-new Mac it will first ask you to install Apple's Command Line Tools (one dialog, a few minutes); re-run it afterwards.

### 1. Install Scout

In Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
```

It checks prerequisites, installs [uv](https://docs.astral.sh/uv) if needed, adds the Scout marketplace to Claude Code, installs the plugin and builds the engine. On a first install it then offers a look at what is already on this computer (`scoutctl try`; nothing goes to Claude unless you say yes, and Ctrl-C skips it). Then it asks a few questions: a name for this Scout instance, your name and email, your timezone (Scout follows your computer's; you can pin another), which detected tools to use, your Slack member ID if Slack is on (Slack → your profile → ⋮ → *Copy member ID*), and your GitHub username and repos if GitHub is on. Every other tool you have connected is offered as a custom connector. Last come a budget per session and per day, and whether to install new releases automatically. It then creates `~/Scout/`, installs the schedule, and offers a long-lived sign-in token for scheduled runs (`scoutctl auth setup-token`) and your first briefing.

To install without questions (a provisioning script, CI):

```bash
curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash -s -- --yes --name "Alex" --email alex@example.com
```

`scoutctl setup --help` lists every flag. In a container or a sandbox with no launchd or cron, add `--no-jobs`: Scout is set up without a schedule, and runs start only when you fire them. That setup adds no `scoutctl` command to `~/.local/bin`; use `~/Scout/scripts/scoutctl` instead.

Setup puts the `scoutctl` command this page uses in `~/.local/bin`. If your terminal answers `command not found`, add `export PATH="$HOME/.local/bin:$PATH"` to your shell's startup file (`~/.zshrc` on a Mac, usually `~/.bashrc` on Linux) and open a new terminal.

Re-running the installer on an existing vault upgrades it, and keeps the engine the vault already records as its manager (a dev checkout, say).

The installer also downloads one small public file from GitHub Releases to tell you if a newer Scout is out; GitHub's download count of that file is how the project counts installs ([what that means for your privacy](../PRIVACY.md#the-installers-version-check)). To skip it, end the one-liner with `| SCOUT_NO_RELEASE_CHECK=1 bash`.

### 2. Add the Mac app later (optional)

Set up this way and want the app too? [Download `Scout.dmg`](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg), drag **Scout.app** into Applications, and open it (it's signed and notarized). It adopts this install as-is — it never modifies an install it didn't create — and shows your action items, upcoming runs, costs and schedule on top of your vault.

**Updating later:** run `/scout-update` in Claude Code — it refreshes the plugin and upgrades your vault without overwriting your edits (conflicts are left as sidecar files for you to review).

### Hosts that serve a checkout (Agnes)

`plugin/` is a marketplace root of its own: `plugin/.claude-plugin/marketplace.json` lists `scout` with source `"./"`, the plugin itself. It is for a host that serves plugin files from a checkout of this repository and can't follow the root marketplace's `git-subdir` source, such as Agnes. Register it like this:

- **Pin a release tag, `vX.Y.Z`. Never `main` or a branch.** A local source serves whatever tree is checked out; on `main` that is unreleased code carrying the last release's version. The tag gives you what the root marketplace's `stable` pin gives Claude Code.
- **Read the manifest from `plugin/`** (Agnes: `manifest_dir: plugin`, `ref: vX.Y.Z`), so `"./"` resolves to `plugin/`.

It is the root manifest with only `scout`, sourced `"./"`. Its version is one of the release's version files (`versioning check` and `scripts/release.sh` cover it), and Scout.app's engine bundle ships the same file. Claude Code users keep the root marketplace.

### Briefings written by Agnes

A second, much smaller plugin, `scout-on-agnes`, lets your own agent on Agnes write the daily briefing from the notes you synced there. It is at the trial stage: a run posts the briefing and the action list to its conversation and changes nothing in your notes. The plugin holds one skill, the text the briefing is put together from, and the engine as one file, `bin/scoutctl.pyz`, which brings its own Python packages.

It is built, not committed here: each release adds a commit to the branch [`agnes-plugin`](https://github.com/Raven-Scout/Scout/tree/agnes-plugin), and `BUILT_FROM` in it names the commit it was built from. The branch only moves forward. No marketplace in this repository lists the plugin. An Agnes admin registers it like this:

- **Pin the full commit id of the build you want** (Agnes: `ref: <40 characters>`), not the branch name, so that a new release reaches your agents only when you change the pin.
- **Read the manifest from the top folder.** The branch is a marketplace root of its own.

The agent's sandbox needs `git`, Python 3.11 or newer as `python3` with PyYAML, the system's time zone data (`/usr/share/zoneinfo`), and a home folder it can write to, where the engine unpacks itself (about 26 MB).

To build it yourself: `.github/scripts/build-agnes-plugin.sh <new-folder> [<commit>]`.

## Quick Start

The one-line installer above is the recommended path. Under the hood, Scout is distributed as a Claude Code plugin via a built-in marketplace catalog (`.claude-plugin/marketplace.json`); to install it by hand instead:

```
/plugin marketplace add Raven-Scout/Scout
/plugin install scout@scout-plugin
```

The first command registers this repo as a plugin marketplace; the second installs the `scout` plugin from it. After installing, the `/scout-*` commands and skills are available in every Claude Code session. Installed this way, run the one-line installer above to build the engine and set Scout up — it finds the plugin you just installed.

> **Other ways to install**
>
> - **One-off (no install):** `claude --plugin-dir /path/to/Scout/plugin` (the `plugin/` folder of a Raven-Scout/Scout clone) loads the plugin for a single session without persisting it. This is how to try local changes.
> - **From a local clone via marketplace:** `/plugin marketplace add /path/to/Scout` (the clone's root, the directory containing `.claude-plugin/marketplace.json`). The manifest pins the plugin to the `stable` branch on GitHub, so this installs the latest release, not the clone's `plugin/` folder.
>
> See [Discover and install plugins](https://code.claude.com/docs/en/discover-plugins) for the full Claude Code plugin documentation.

`scoutctl setup` detects your connected tools (MCP connectors, `gh` CLI), collects your details (name, Slack ID, email), scaffolds the Scout directory with a knowledge graph ontology, assembles personalized skill files from phase modules matching your connectors, and configures scheduling. On an existing vault it upgrades instead.

Check your installation at any time:

```
/scout-status
```

This shows connector health, schedule status, knowledge base freshness, knowledge graph health, budget tracking, and recent run history.

Launch sessions manually with skills:

```
/scout-briefing       # Morning briefing (or auto-detected mode)
/scout-consolidation  # Delta scan
/scout-dream          # Evening self-improvement
/scout-research       # Knowledge expansion
```

Or run interactive sessions in the current conversation:

```
/scout-work           # Walk through today's action items one at a time, approve each action
/scout-plan           # Plan the day: estimates on a 15-minute grid, calendar blocks after you approve, learns from actual times
/scout-meta-review    # System-level audit — are sessions running, is the mistake audit trending well, are self-improvements flowing?
```

Ask about a project, person, meeting or decision in any Claude Code session on a machine with a Scout vault, in the vault or in another repository ("where are we on X?"), and the `scout-ask` skill answers from the knowledge base first, checking the live tools only when the record is stale. It finds the vault from Scout's configuration with `scoutctl kb vault` (never from the folder you are in), runs only read commands, which write nothing but Scout's own cache, and outside the vault treats what it reads as context: nothing from the knowledge base goes into that repository's commits, PRs, issues or files.

Other agents (Codex, Gemini CLI, Antigravity, or any that can run a command) ask Scout with `scoutctl query search|get|related|info --as <agent>`, which prints JSON. Each agent sees only what Scout's privacy policy gives it: an agent listed under `privacy.delegates` sees what that delegate may, any other sees what `scout-ask` sees outside the vault. See [docs/query-cli.md](../docs/query-cli.md). A client that reaches tools only through a connector, such as a Claude chat, uses the same verbs from `scoutctl mcp serve`, a remote MCP server with one token per agent: see [docs/mcp-server.md](../docs/mcp-server.md).

## How It Works

Six session types, split into **scheduled background sessions** (Briefing, Consolidation, Dreaming, Research) and **interactive conversation sessions** (Work, Meta Review):

### Morning Briefing (once per day, weekdays)

Full cold-start. Reads the entire knowledge base, queries every connected tool, cross-checks findings against each other, writes a fresh action items file, and updates the KB. Every action item must pass a multi-point cross-check before being committed — a meeting on your calendar is verified against transcripts, a Linear issue is verified against GitHub PRs, an email thread is verified against Slack messages. The briefing also queries the knowledge graph for personal tasks, deadline escalations, and birthday alerts. The briefing ends with a notification summarizing what needs your attention today.

### Weekend Briefing (Saturday/Sunday mornings)

A lighter version designed for weekends. Focuses on personal tasks from the knowledge graph, urgent work deadlines, Gmail, Calendar, and GitHub PR reviews. Skips deep Slack channel scanning and Granola transcript processing. Includes a Monday Preview section to help prep for the upcoming week.

### Consolidation (four times a day, weekdays)

Lightweight delta scan in six phases:

1. **What the user did** — Reads recent Claude Code sessions, sent messages, committed code, and updated issues to build a picture of your activity since the last run.
2. **What happened** — Queries all connectors for new events: messages, meetings, emails, issue updates, PR activity.
3. **Per-item reconciliation** — Walks each action item and reconciles it against fresh data from both phases. Updates, flags staleness, resolves contradictions. Also checks personal task completion signals (e.g., Gmail confirmations).
4. **KB audit** — Picks files for deep review. Every audit must pass a depth gate: "Would the user learn something new from what I touched?" Surface-level timestamp updates don't count. Includes GOOD vs BAD examples of audit work.
5. **Commit** — Stages all changes and commits with a descriptive message summarizing what was found.
6. **Notification** — Sends a summary of new findings, updated action items, and KB changes. Always mentions review queue items if any were added.

### Dreaming (twice every evening, plus weekend mornings)

Self-improvement loop:

1. **Feedback processing** — Reads reactions and replies on Scout's notifications. A thumbs-up on an action item confirms it was useful. A thumbs-down flags a pattern to avoid. Scans for inline comment markers (`//==<< comment >>==//`) embedded in KB files. These signals feed back into future runs via the mistake audit.
2. **KB deep work** — Runs knowledge graph integrity checks (ontology validation, personal task staleness detection). Scores KB files by staleness, importance, and interconnectedness. Picks the highest-value targets for deep improvement — restructuring, merging related notes, surfacing buried insights. Generates a Scout Digest summarizing all sessions and items needing user attention.
3. **Wishlist** — Checks the wishlist for user-requested features or improvements and maximizes progress — completing multiple sub-tasks or even multiple items per run.

### Research (weekdays at 14:00, plus extra runs when the budget allows)

Knowledge expansion:

1. **Target selection** — Answers your comments on Lab threads first, runs due experiments, then works one or two threads in depth. With room for more threads, scores KB entities by research need (recently interacted, thin context, high priority) and proposes new ones for you to approve.
2. **Deep research** — Web search, documentation reading, GitHub activity scanning, internal tool queries. Different research depth guidelines for people, organizations, projects, and technologies.
3. **Knowledge integration** — Updates entity files, extends the knowledge graph with new relationships, creates new entity files for discovered entities. Validates against the ontology schema.
4. **Commit & notify** — Commits findings, updates the session log, sends a concise summary to the user.

### Work (interactive, user-triggered)

Runs in the current conversation instead of as a background process. Walks through today's action items one at a time — presenting each item with fresh context (latest PR state, last Slack reply, meeting conflicts), a recommended action, and a draft of any outbound message or command. Executes each item only with explicit approval (`do it`, `skip`, or a modification).

Commits land in the git log as `work [HH:MM]: <summary>`, distinguishing manual work from scheduled runs.

### Meta Review (interactive, diagnostic)

A system-level audit that sits above the individual session types. Does not read SKILL.md or DREAMING.md — instead it reviews the Scout system itself: are sessions actually running? Is the mistake audit trending better or worse? Are self-improvements flowing, and are their tests keeping or undoing them? Is the data-source coverage matrix consistent across session types? Writes a report to `knowledge-base/meta-review-YYYY-MM-DD.md`, applies low-risk quick fixes directly, and recommends changes for anything that needs judgment. Run weekly, or when something feels off.

Everything is a git repo. Every change Scout makes is committed with a descriptive message. The commit history is as much a part of the system as the files.

### Meeting Management

Scout tracks your recurring meetings in `meetings/`. Each meeting has:
- A **home file** with attendees, running themes, key decisions
- **Dated session files** that evolve through three phases: prep → notes → synthesis

Before each meeting, Scout generates a prep file with context from the last session, related project status, and suggested talking points. After meetings, it finds transcripts from Google Drive, synthesizes them with your manual notes, and propagates decisions and action items to project files.

### Inbox

`inbox.md` is your quick-capture file. Dump anything — meeting notes, reminders, ideas, personal tasks. Scout processes it every run and routes entries to the right place:
- Meeting notes → the relevant meeting's home file
- Action items → today's action items
- Personal tasks → knowledge graph entities
- Ideas → a comment on a matching Research Lab thread, or a proposal for a new one

### Event triggers and Telegram replies (off by default)

Scheduled runs fire on time. Scout can also fire on events: a Slack mention, a GitHub notification, one of its own engine events, or a message you send its Telegram bot. The code is finished but **off by default**: no trigger file ships, and with none Scout does nothing on events.

To turn triggers on, create `<vault>/.scout-state/triggers.yaml`. Each trigger names a `source` (`slack`, `github`, `scout_internal` or `telegram`), a `match.type`, an `action.kind` (`notify`, `run_skill` or `interactive`) and a mandatory `daily_fire_cap`. Check the file with `scoutctl trigger validate`; the next 5-minute tick picks it up, and `scoutctl trigger list` and `scoutctl trigger stats` show what is set up and what fired. Delete the file to turn triggers off again, or set `enabled: false` on one trigger. Slack mentions need a user token with `search:read` in `~/.scout-secrets/slack-search-token` and `connectors.inputs.user_slack_id` in `scout-config.yaml`; GitHub needs a signed-in `gh`. The engine spec is [`docs/specs/event-triggers.md`](../docs/specs/event-triggers.md).

To have Scout answer your Telegram messages within minutes, instead of at the next scheduled run, follow §8 of [`telegram-setup.md`](engine/scout/docs/connectors/telegram-setup.md): it is one `source: telegram` trigger, after outbound Telegram is set up and `/scout-update` has installed `RESPOND.md` and `run-respond.sh`.

## Pre-Session Hooks

Scout's runner scripts call three shell hooks before launching Claude. Each hook writes a cache file into `.scout-cache/`, which the skill files read instead of running the same queries from inside the session. This trades a few seconds of shell work for a meaningful reduction in tool calls and tokens per session.

| Hook | Output | What it replaces |
|------|--------|-----------------|
| `hooks/kb-pre-filter.sh` | `.scout-cache/kb-filter.md` — KB files bucketed into stale / fresh / undated, with ages | Reading every KB file's `last_updated:` / `last_verified:` frontmatter from inside the session |
| `scripts/pre-session-data.sh` | `.scout-cache/session-context.json` — recent git log, open PRs, PR review requests, KB file dates, open personal tasks, each KB path and task labelled with its privacy `visibility` | `git log`, `gh search prs`, the engine's labelled knowledge graph |
| `scripts/cc-session-cache.sh` | `.scout-cache/cc-sessions.md` — non-Scout Claude Code sessions from the last 24h: project paths, first prompts, files touched | Discovering + parsing `~/.claude/projects/*/*.jsonl` manually |

The `.scout-cache/` directory is gitignored — everything in it is recomputed on every run. If a hook fails, the runner script continues anyway and the skill falls back to live queries. Hooks never block a run.

## Supported Connectors

| Connector | What it provides | Required? | Connect via |
|-----------|-----------------|-----------|-------------|
| Slack | Message monitoring, outbound tracking, **the daily summary DM and 👍/👎 feedback on it** | No. See [Without Slack](#without-slack) | claude.ai connector |
| Google Calendar | Meeting context, scheduling verification | No | claude.ai connector |
| Gmail | Email tracking, sent mail verification | No | claude.ai connector |
| Linear | Issue tracking, status sync | No | claude.ai connector (or the Linear Claude Code plugin) |
| GitHub (`gh` CLI) | PR tracking, commit monitoring, review requests | No | `gh auth login` |
| Granola | Meeting transcripts | No | claude.ai connector |
| Fathom | Meeting transcripts | No | An MCP server named `fathom` in Claude Code |
| Google Drive | Documents, meeting notes | No | claude.ai connector |
| Claude Code sessions | Work session history | No (auto-detected) | — |
| Telegram | A private chat for the summary after each run, with or instead of Slack | No | [`telegram-setup.md`](engine/scout/docs/connectors/telegram-setup.md) |

Scout works with any subset of connectors. More connectors means richer cross-checking, but even a Calendar-only Scout is useful. The setup wizard detects what you have and assembles skill files accordingly. Connect claude.ai connectors at [claude.ai/settings/connectors](https://claude.ai/settings/connectors) — scheduled runs use these. You can also add your own connector to detection via `~/Scout/connector-probes.local.yaml` (same format as [`templates/connector-probes.yaml`](templates/connector-probes.yaml)).

### Without Slack

Scout doesn't need a chat app. Two things Slack would do work without it:

- **A desktop notice when a briefing is ready**, with up to three open 🔴 and 🟡 items. By default (`auto`) it shows only when no summary goes to Slack or Telegram. A task that names or links a private note, has a private context note, or sits under such a task is left out, and when Scout can't check, the notice names no task at all. It can't recognise private content retold in other words. To always or never get it:

  ```yaml
  notify:
    desktop_briefing: always   # auto, always or never
  ```

  `scoutctl notify briefing --dry-run` prints what it would say now. On a Mac the notice comes from macOS's script runner, so clicking it doesn't open Scout. On Linux it needs `notify-send`.
- **Feedback on what was useful.** Scout reads it the next time it dreams, and a note saying why teaches it the most:

  ```bash
  scoutctl feedback useful --by-id A1B2
  scoutctl feedback not-useful --by-id C3D4 --note "Sam already handles these"
  scoutctl feedback not-useful --briefing --note "too long"
  scoutctl feedback clear --by-id A1B2
  scoutctl feedback list
  ```

  The id is the `[#A1B2]` on the task. A mark never closes the task. Marks are kept for 60 days in `~/.local/state/scout/`, outside your Scout folder, and scheduled runs can read them but not make or change them.

### Custom connectors

Scout reads more than the tools it ships instructions for. Anything you have connected to Claude Code (a mail suite, a chat tool, a CRM, a support desk) can become a **custom connector**:

- During setup, `scoutctl setup` offers every connected server no connector reads yet.
- Later, run `/scout-connect` in Claude Code, or `scoutctl connectors setup` in a terminal.
- In one step: `scoutctl connectors uncovered` lists the connected tools Scout doesn't read yet, and `scoutctl connectors custom connect --server '<name>'` adds one. Claude may write the definitions, so run it with `--dry-run` first to see what it would add.

**Microsoft 365 is ready-made.** Connect it on claude.ai, and Scout adds Outlook mail, Outlook calendar, Teams, and SharePoint and OneDrive from definitions it ships, with no drafting. It first checks which of them your account really has: a personal Microsoft account has no Teams tools, so Scout leaves Teams out. The connector can also send mail and post in Teams; Scout turns those tools off for every Claude session in your Scout folder. To allow them there, remove `restrict_tools: true` from its entries in `connectors.custom.yaml`. The tool names come from Anthropic's published list and haven't been tried on a real Microsoft account yet. If they have changed, Scout drafts the definitions like any other tool's.

For any other tool, Scout drafts each definition for you through a headless Claude call: it reads the server's tool list and picks a few **read** tools for what's new (inbound), what you did (outbound) and what to look up on demand. It's meant to leave out tools that send, post, create, update or delete. Look the draft over and confirm it; it's saved in `~/Scout/connectors.custom.yaml` and survives upgrades. A tool that needs you to sign in first says so: sign in, then run `/scout-connect <server>` again.

## Knowledge Graph

Scout maintains a formal knowledge graph alongside the traditional markdown KB files. The ontology defines entity types (person, project, task, organization, technology, pet) with typed properties and relationships.

### Entity Files

Entity files are markdown files with YAML frontmatter:

```yaml
---
name: Jane Smith
type: person
email: jane@example.com
slack_id: U12345
role: Engineering Lead
relationships:
  - type: works_on
    target: "[[Project Alpha]]"
  - type: employed_by
    target: "[[Acme Corp]]"
---

# Jane Smith

Additional context about Jane...
```

### Parser

The knowledge graph parser (`knowledge-base/ontology/parser.py`) is a command-line shim over `scoutctl kb`, which runs the graph in the engine and labels every result: private notes print with a `[private] ` marker (and `_label` in JSON). Without `scoutctl` on PATH it refuses to run rather than read the KB unlabelled. In a terminal, call `scoutctl kb` directly. Python code uses `scout.kb.ontology.KnowledgeGraph`.

```bash
# Validate all entities against the schema
scoutctl kb validate

# Show entity and relationship counts
scoutctl kb stats

# Query entities by type
scoutctl kb query --type task

# Look up a specific entity
scoutctl kb entity "Jane Smith"

# Show relationships for an entity
scoutctl kb related "Jane Smith"
```

### Personal Tasks

Personal task entities (`knowledge-base/personal/task-*.md`) track non-work items like vet appointments, taxes, and errands. They have special fields:

- `domain: personal` — marks them as personal vs work tasks
- `deadline` — date-based priority escalation (3 days out → urgent)
- `completion_signal: gmail_confirmation` — auto-resolve when a matching email appears
- `status: open/completed` — tracked across daily action items

## Sync with Agnes (Personal Knowledge Repository)

Agnes can host a private copy of the vault, which Agnes calls your **Personal Knowledge Repository**: only you can fetch or push it, not an Agnes admin. `scoutctl repo` keeps it in step:

- `scoutctl repo link --agnes-url https://agnes.example.com` asks for an Agnes personal access token and keeps it in `~/.scout-secrets/`, outside the vault. It creates the repository if needed and pushes one snapshot of the vault's HEAD; earlier history stays on this computer. It also turns OTLP content export off for sessions in the vault (`.claude/settings.json`).
- `scoutctl repo sync` replays commits made in Agnes onto the vault, one vault commit each, then pushes one Agnes commit per new vault commit.
- `scoutctl repo unlink` forgets the link here (`--delete-remote` also deletes the repository on Agnes).
- `scoutctl repo preview` shows what would upload from HEAD, without network or token: counts by folder, and every path with `--paths`. Run it before you link.
- `scoutctl repo pull-research` brings home the research an Agnes agent saved for you, and nothing else (below).

**Research from Agnes comes home on its own (`scoutctl repo pull-research`).** An agent you ask for research in Agnes saves it as one new note under `knowledge-base/from-agents/agnes/` in the hosted copy. Pulling is off until you run `scoutctl repo pull-research --enable` yourself (a scheduled run is refused). That needs the link and `knowledge-base/from-agents/agnes/**` in `privacy.sync_only`; when the list leaves the folder out, `--enable` names the `scoutctl repo sync-only` step to take, and never widens the list itself. Once it's on, the schedule tick pulls every 15 minutes, between runs and never in the 5 minutes before one; `scoutctl repo pull-research` on its own pulls once, and `--disable` turns it off.

- **It only pulls.** Nothing is pushed, so Agnes's copy of your other notes stays as of your last `scoutctl repo sync`, and that sync uploads your own work on top of the notes as usual.
- **It takes research notes and nothing else.** A commit comes home only when its message is exactly `inbox: research note from Agnes` and it only adds new, unaccepted notes (`source: delegate:agnes`, `visibility: private`) in that folder. At the first other commit the pull stops and leaves it, and everything after it, for a full `scoutctl repo sync`.
- **It stops when git could show the notes to a run.** Before it fetches anything it adds `/knowledge-base/from-agents/agnes/** -diff` to the vault's `.git/info/attributes`, so `git show` and `git diff` say "Binary files differ" for the folder. If that file is a symlink, or a later line undoes this one, the pull stops and says what to fix. The tick adds the line whenever the vault's history holds such a note, pulling on or off, so a fresh clone gets it too.
- **It waits rather than collide.** It commits under the Repository Writer Lease and the vault's session lock, and waits for the next tick while a run or Agnes holds either, while your HEAD is detached or in a merge, rebase, cherry-pick or revert, and while an earlier pull is still going. One pull brings home at most 50 notes; the next tick's pull goes on from there. A `scoutctl repo sync` started in the few seconds it commits is refused with `repository_lease_held`; run it again a moment later.
- **Notes arrive unaccepted, as Agnes.** Scheduled runs see neither their text nor their titles until you accept them, and each note's commit names `Agnes <noreply@agnes.invalid>`, whatever name the hosted copy's commit carried.

**You decide on each note (`scoutctl inbox review research`).** The list shows every research note that waits for you, newest first, with its text (hidden characters as `\u{...}`) its id (the 32 characters in its file name) and the command that accepts it. `--json` prints it for programs, with each file's `sha256`, and `scoutctl inbox review` names the waiting notes too. Only you can run these; a scheduled run is refused. While a run is live the list still works, but showing, accepting or rejecting a note is refused as busy: try again once it ends.

- `scoutctl inbox review research-accept <id>` shows the note, asks you to type the id again, and accepts only the text it showed. Without a terminal, pass `--confirm <id> --previewed <sha256>`, with the `sha256` from the list: a note that has changed since is refused. Accepting adds `accepted_at` to the note and names the file after its title (`2026-12-15-how-solar-tariffs-work.md`), in one commit; the text doesn't change and the note stays private. Scheduled runs read it from then on. It refuses a note with uncommitted edits, one that isn't marked private, and one that holds `//==<<`, `>>==//` or `scout: user:`, which a run would take for your own words. It also refuses one whose frontmatter holds more than the fields Agnes writes (another field, a comment, a list), or a title, agent or run that YAML reads as a number or a date, because the review doesn't show you those as they are written. Edit the note and commit it, then accept it. A note whose new name git ignores is refused before anything is written.
- `scoutctl inbox review research-reject <id>` removes the note in a commit. Git history keeps it, and a later pull doesn't bring it back.
- Both refuse while the vault is on no branch or in the middle of a merge or rebase, and both leave a note alone that you save while they run. One stopped part-way names the files to check. One killed part-way can leave the note under a hidden name beside it (`.<name>.<8 characters>.md`), alone or as a second name; the list and the count still show the note, runs can't read it, and the next accept or reject of that note, or the next research pull, gives it back its name. When Scout can't tell which hidden file is the note (there are two, or it is a link or has another name elsewhere), the list names them instead of showing the text. Once git has the accepted note and no longer the original, a hidden copy of the original that turns up in the same folder, say from a backup, is left alone and isn't listed. If you moved the accepted note to another folder, or rejected the note, the original is listed again. Accept and reject refuse a note that git had once and has no longer: it may have been accepted or rejected already, so check that before you delete the file. Another file left there under such a name, which may hold your edit, is never moved or removed: accept and reject refuse and name it. An accept killed part-way can also leave the accepted copy uncommitted under its new name, which runs can read. While the note is still listed, that accept isn't done: accepting it again commits that copy, and rejecting it removes the copy too. If the copy was edited or is in git already, both refuse and name it, and you choose what to keep. The original of a note you accepted earlier can also come back as a waiting note: accept refuses it, and reject removes only the original. A hidden `.tmp` file that accept left is removed by the next accept or reject, or the next research pull, when it is empty or a note holds its text too. A note file Scout can't read is listed by its name, and neither works on it.
- A note you leave alone stays as it is, unread by runs: nothing expires. A briefing may say how many notes wait, never what they say.

The commit hook doesn't check these notes for size, long lines, citations or links, since the text is the agent's; its privacy checks hold as everywhere.

`scoutctl health` and `scoutctl bootstrap doctor` report a stopped pull at once, with the fix (usually `scoutctl repo sync`), a pull that hasn't reached Agnes for a day (pulls that only waited count as not reaching it), and a vault whose git would print the notes. There is no separate notification. The state is in `.scout-state/research-pull.json`, which a scheduled run can't change.

**Only named folders (`privacy.sync_only`).** To put only some folders on the server, list them in `scout-config.yaml`:

```yaml
privacy:
  sync_only:
    - "knowledge-base/projects/**"
    - "notes/shared"          # a plain path takes in everything under it
```

Everything else stays on this computer, a new folder included, and isn't named on the server either: the commit messages, the Local-Only list Agnes is told, and `.scout-state/privacy-policy.json` hold nothing outside the list. Local-Only and secret paths inside the list still stay home. Entries match paths exactly as written, case included: `Projects/` is not `projects/`. The list is pinned when you link, or at the first sync after you add it. Narrowing it in the config takes effect at once. Widening or removing it needs `scoutctl repo sync-only --accept`, which a scheduled run can't do; to remove it, commit the removal and sync first. What was on Agnes before the list stays in its history; for a clean start, `scoutctl repo unlink --delete-remote`, then link again. A note written in Agnes outside the list can't come home: sync warns, names the commit that still has it, and takes it off Agnes's current files. The check runs on this computer only, so an older engine or another clone of the vault could push more. Keep `scout-config.yaml` off the list unless the server may see your whole `privacy:` block. A stop made in Agnes's own pages is written back into that file, so on a vault that doesn't mirror it the stop lives in Agnes only; `scoutctl kb shares` shows it either way.

**How a path in the `privacy:` block is read.** Paths start at the vault's root, with no `./` or `/` in front. `*` and `?` stay inside one folder level, and `**` crosses levels.

| Entry | What it takes in |
|---|---|
| `notes/health/**` | everything under `notes/health/` |
| `notes/health` or `notes/health/` | the same, and a file of that name, **in a list that keeps files in** |
| `*/health`, `**/health` | every `health` file or folder one level down, or at any level, and everything under it, **in a list that keeps files in** |
| `TRADING.md` | that one file, at the vault's root |
| `notes/*` | what is directly in `notes/`, one level only: not `notes/health/knee.md` |
| `notes/health*` | what is directly in `notes/` with a name that starts so; nothing inside a folder that matches |

The lists that keep files in are `local_only_add`, a `private` entry of `visibility_defaults`, a delegate's `never`, `shared_files_add` (it has files checked before they leave), and an entry of `federation_ceilings` or `federation_defaults` as far as it narrows a share. They match a path in any letter case. What lets a file out matches only what it spells, so a folder needs `/**` there: a `normal` entry of `visibility_defaults`, the scope a `federation_defaults` entry gives, and a delegate's `allow_unscanned`. `sync_only` lets files out too and also matches only the letter case it is written in, but there a path with no wildcard in it takes in everything under it.

**What never leaves this computer:** machine plumbing (`.scout-logs/`, `.scout-cache/`, `.claude/`, `.venv/`, `.obsidian/`, `.mcp.json`, `.env*`, most of `.scout-state/`), secret files (`*.pem`, `id_rsa*`, `.scout-secrets/`), every `privacy.local_only_add` path in `scout-config.yaml` (trading folders, once `/scout-update` asked you), whatever `sync_only` says, and every path Agnes keeps on your Local-Only list. Personal notes and the inbox do sync, marked private: only you and your own runs see them. Each pushed commit carries `.scout-state/privacy-policy.json`, the effective privacy policy plus every file's label, which Agnes indexes by.

**One writer at a time.** Agnes lets one place write the repository at a time, this computer or a run in Agnes, through its **Repository Writer Lease**. Once the vault is linked, every scheduled run takes the lease before it writes anything, renews it every five minutes while it runs, and gives it back when it ends, on an error too. If Agnes holds it (an Agnes-hosted run), the run is skipped and recorded as `lease_held`. If Agnes can't be reached, the run is skipped as `lease_unavailable`: a run that can't take the lease can't tell whether Agnes is writing. Both show in `scoutctl health` (`lease.held`, `lease.unavailable`) next to the other run outcomes. Link and sync push under the lease too: a `scoutctl repo sync` during a scheduled run uses that run's lease rather than asking for another, because Agnes ends the old lease when the same holder asks again. The lease token lives in `~/.scout-secrets/agnes-knowledge-repo/<vault id>.lease.json` (mode 600), never in the vault or on a command line. `scoutctl repo lease status` says who holds it. A run killed before it gives the lease back has it released by its keepalive or the next run, and Agnes ends it after 20 minutes in any case. An unlinked vault never asks for the lease.

**Link refuses** until `/scout-update` has walked you through the privacy step, while `scout-config.yaml` can't be read, and while a root-level file or a folder that looks like trading or brokerage data (`TRADING.md`, `portfolio.csv`, `brokerage/`) would sync: make it local-only (`scoutctl bootstrap privacy-migrate --local-only '<path>'`) or confirm it once with `--confirm-sync '<path>'`. Saying no to `/scout-update` about a path (`privacy.local_only_declined`) only stops it asking again; it doesn't confirm the sync. Sync re-checks the last two every time.

**Sync refuses a file moved out of a path Agnes keeps local-only.** When a commit since the last sync moves a file from a Local-Only Path you set in Agnes (not one from `privacy.local_only_add`, which you may move out of) to a path that uploads, `scoutctl repo sync` stops before it changes anything and names the new path. If it should upload, run `scoutctl repo sync --confirm-sync '<new path>'`; that counts for that sync only. If not, add the new path to `privacy.local_only_add`. The commit hook blocks a scheduled run's move out of such a path too. It runs offline, so it uses a copy of Agnes's list in `.scout-state/repo-sync-host.json`, which link, sync and every scheduled run (when it takes the lease) refresh. If that copy is missing or more than a week old, the hook only warns, and `scoutctl bootstrap doctor` says so.

**A sync can stop anywhere and be run again.** What came from Agnes stays on both sides, and what this computer already pushed isn't copied back over later work here.

**Sharing changes need a commit.** After `scoutctl kb share` or `kb unshare`, commit `scout-config.yaml`, then run `scoutctl repo sync`. Link and sync refuse while the file's sharing settings differ from the last commit, and nothing is pushed, so a share you have and a share you're changing can't get mixed up.

**Scheduled runs keep shared notes current (`privacy.shared_edits`).** By default (`checked`) a scheduled run may add or reword lines in a note that is already shared, such as a project page's "Where it stands". The nightly KB pass may rebuild a shared project page when every other note in its folder is shared with at least the page's readers (unshared files the rebuild's own commits added, such as its archive copy, don't count, so it can take several nights); otherwise the pass is told to only cut lines, which the hook can't tell from new prose. The commit hook checks every added or changed line. It matches the names, titles, aliases and links of private notes, local-only notes and notes shared with fewer people, and quotes of notes shared with you, through HTML entities and markup too, and a `%%privacy:allow%%` marker doesn't let a run's line through. **It does not read what a private note says, nor email, Slack or meetings:** a run that restates a private fact without naming its note passes, and so do initials, a role, a first or last name alone (unless it is an alias), a reordered name ("Rivers, Sammy"), parts joined by `.` or `/`, look-alike letters, and anything from unshared notes or connectors. The phase rules tell runs to write only what came from that note, notes shared with the same people, or sources those people were in. A run still can't share a note more widely, set or change `federation_scope`, add a marker, make a private note normal, write a shared note that isn't UTF-8 text, or change a non-note file in a share (a `.csv`, an `.xlsx`). To keep shared notes as they are unless you edit them yourself, set it to `refuse`:

```yaml
privacy:
  shared_edits: refuse   # or: checked (the default)
```

A run's addition to a shared note is then refused, and it proposes the edit in your review queue instead. Any other value counts as `refuse`. Only you can change it: the hook refuses a scheduled run's edit to the `privacy:` block.

**An unshare stops at once.** On a linked vault, `scoutctl kb unshare` first asks Agnes to stop the share, so its readers lose it from their next read, before any sync; a stop covers the whole folder, notes added to it later included. It can stop one member of a shared group too, which the vault can't say, so that stop lives in Agnes. Agnes stops only a whole share: unsharing a subfolder of a shared folder still waits for the next sync. `scoutctl kb shares` lists the stops (who, since when) and the ones cleared in the last 30 days. Only `scoutctl kb share`, run by you at the keyboard with the vault's personal access token, clears a stop, and only for the people it names; a scheduled run, an agent run and a delegate checkout are refused, and Agnes's own pages can stop a share but never reopen one. An Agnes without the stop (before A8b) keeps the old behaviour: the stop takes effect at the next sync. When Agnes has written commits on top of your last push (a stop it wrote into `scout-config.yaml`), `scoutctl repo sync` pulls them before it pushes.

**Other uncommitted `scout-config.yaml` edits can only make a mirror stricter.** Until you commit the file, the stricter of its privacy settings and the last commit's applies, and the sync says so: what either keeps home stays home, and what either marks private is private. While they differ, an entry that opens up part of a private folder can lose to that folder, so a file can be stricter than either version says. A file only the uncommitted settings would upload stays home, and comes off Agnes's current files if an earlier sync uploaded it.

**A dropped commit gets a warning.** If a `git reset` or rebase drops commits that brought a file here from Agnes, the sync names each file it takes off Agnes's current files and how to read it from the repository's history, which keeps it.

### Reading what colleagues share with you

A colleague can share a folder or a note of their Agnes repository with you. Your Scout reads it through your Agnes connector:

1. Connect Agnes as a custom connector on a **personal access token** (`/scout-connect`). Agnes doesn't offer these tools to a connector signed in through its OAuth flow.
2. If the connector has `restrict_tools: true`, run `scoutctl connectors custom allow-shared-notes <key>` (`/scout-update` offers it). It adds the three read-only tools and nothing else. Without `restrict_tools`, the connector can already call them.

**What it reads stays private to you**, on the same surfaces as your own private notes, and that doesn't depend on your own sharing being on. A run cites it as `<owner>'s shared note <path>` with a short excerpt. A note it files from one carries `source: shared:<owner-email>:<path>` and `visibility: private`; `kb lint` blocks one that isn't private, and blocks one in anything you share. Agnes shows the owner which notes you were shown, never what you searched for.

**What `check-outbound` refuses and what it can't.** It refuses the note's path (a shared folder by its full path only), a title of three words or more, a quote of ten words or more, a close rewording of one of its sentences and the citing form, on every shared surface. It can't see a paraphrase in other words, a single fact, a shorter quote, a translation, or a read made where the hook doesn't run (the `agnes` CLI in a shell, another computer). The phase rule tells a run not to write those, but that is an instruction, not a check. It also can't tell public text from private: when a shared note quotes a public document (product docs, a published page), that public text becomes refusable too, so a scheduled run's Slack draft quoting the same document is blocked and the owner's own send is warned. What you've read can't be recalled, by you or the owner; removing a share stops future reads only.

## Budget System

Scout includes a budget tracking and rate limit detection system:

- **Budget check** (`scoutctl budget check`, called by `scripts/budget-check.sh`) — runs before every session. Calculates rolling window cost, checks for recent rate limits, and skips sessions when budget is exhausted. Inspect the limits with `scoutctl budget show`; change them with `scoutctl budget set` (defaults: $50/day, 5-hour window, skip at 80%).
- **Session cost tracker** (`scripts/write-session-cost.sh`) — logs each session's cost as JSONL for analysis.
- **Rate limit detection** (`scripts/rate-limit-detect.sh`) — finds the limits Claude Code itself reports at the end of a failed run and triggers backoff. A line that only mentions a limit (a connector's, a note's) doesn't count. When Claude Code names when its usage limit resets, the backoff lasts exactly until then.
- **Heartbeat** (`scripts/heartbeat.sh`) — polls every 30 minutes to trigger extra dreaming or research sessions when budget is available and work is pending. How often it may do so is set by the `heartbeat:` block in `scout-config.yaml` (see *"Scout runs extra dreaming sessions too often"* below).

## Architecture

Scout is built from **phase modules** — small, focused markdown files that each handle one aspect of the workflow. During setup, the wizard selects the modules matching your connected tools and assembles them into complete, self-contained skill files.

### Plugin structure

```
plugin/
  README.md
  CHANGELOG.md
  changelog.d/
  .claude-plugin/
    icon.png
    marketplace.json
    plugin.json
  commands/
    scout-connect.md
    scout-meta-review.md
    scout-plan.md
    scout-setup.md          -- Retired: points to Scout.app or scoutctl setup
    scout-status.md
    scout-update.md
    scout-work.md
  skills/
    scout-ask/
    scout-briefing/
    scout-consolidation/
    scout-dream/
    scout-research/
    scout-respond/
  phases/
    agnes/
    connectors/
    core/
    custom/
    modes/
    presets/
    research/
    respond/
  templates/
    .gitignore.tmpl
    action-items/
    connector-probes.yaml
    docs/
    hooks/
    inbox.md.tmpl
    knowledge-base/
    meetings/
    review-queue.md.tmpl
    run-dreaming.sh.tmpl
    run-research.sh.tmpl
    run-respond.sh.tmpl
    run-scout.sh.tmpl
    scout-mistake-audit.md.tmpl
    scripts/
  hooks/
    hooks.json
    prefilter.sh
  tools/
    migrate-mode-names.py
    regenerate-connector-health.py
  scripts/
    eval.sh
    gen-render-history.py
    install-venv.sh
    spikes/
    vault-repoint-monorepo.py
  engine/
    README.md
    bin/
    deploy/
    pyproject.toml
    scout/
    tests/
```

The repository-root [installer](../install.sh) sits next to `plugin/`. The `plugin/scripts/install-venv.sh` script prepares the bundled engine.

### What gets created in your Scout directory

```
~/Scout/
  SKILL.md                  -- Assembled skill file (briefing + consolidation)
  DREAMING.md               -- Assembled skill file (dreaming)
  RESEARCH.md               -- Assembled skill file (research)
  RESPOND.md                -- Assembled skill file (respond)
  run-scout.sh              -- Briefing/consolidation runner (calls pre-session hooks)
  run-dreaming.sh           -- Dreaming runner (calls pre-session hooks)
  run-research.sh           -- Research runner
  run-respond.sh            -- Respond runner
  scout-config.yaml         -- Your configuration (connectors, budget, auto-update)
  connectors.custom.yaml    -- Your custom connectors (created with the first one)
  .scout-state/schedule.yaml -- When each session type runs (edit here or in the Mac app)
  inbox.md                  -- Quick-capture file (processed every run)
  meetings/                 -- Meeting registry + per-meeting folders (prep/notes/synthesis)
  governance-pending/       -- Governance changes waiting for your OK (shown in the Changes tab; created when needed)
  hooks/
    kb-pre-filter.sh        -- Pre-session: bucket KB files by staleness
  scripts/
    budget-check.sh         -- Pre-run budget verification (wraps `scoutctl budget check`)
    claude-with-retry.sh    -- Launches Claude with retry + auth-failure diagnostics
    write-session-cost.sh   -- Session cost logging
    rate-limit-detect.sh    -- Rate limit signal detection
    heartbeat.sh            -- Opportunistic session triggering (+ daily lane-liveness check)
    run-outcome.sh          -- Post-run: record how each run ended; notify on repeated failures
    git-safe-commit.sh      -- Commit explicit paths behind a cross-session mutex (never `git add -A`)
    scoutctl                -- Runs the engine this vault uses, for the scripts here
    vault-freshness.py      -- Pre-session: rank KB files by last git commit vs. freshness budget
    session-lane-liveness.py -- Daily: flag a session type that has stopped producing commits
    pre-session-data.sh     -- Pre-session: gather git log, PRs, KB dates, tasks
    cc-session-cache.sh     -- Pre-session: summarize non-Scout CC sessions
    …                       -- Helpers the runners call (locking, timezone, daily file, backfill)
  knowledge-base/           -- Your persistent knowledge base (Obsidian vault)
    knowledge-base.md       -- KB index
    people.md               -- People directory
    channels.md             -- Channels Scout monitors
    topics/                 -- Topic notes
    sources/                -- What individual sources said, by month
    session-log.md          -- Index of the monthly run logs in session-log/
    ontology/
      schema.yaml           -- Your schema override (optional; absent = the packaged schema)
      parser.py             -- Query engine for the knowledge graph
      entities/             -- Organization entity files
    people/                 -- Person entity files
    personal/               -- Personal task and family entity files
    projects/               -- Project files (index: projects/projects.md)
    lab/                    -- The Research Lab: one folder per thread (front page, experiments)
    scout-mistake-audit.md  -- Error-pattern log written by dreaming
    review-queue.md         -- Claims waiting on user verification
  action-items/             -- Daily action items
    archive/                -- Older-than-7-days action items
    meeting-prep/           -- Auto-generated meeting prep docs
    render.py               -- Optional MD → HTML dashboard
  docs/
    meeting-home-template.md -- The shape of a new meeting's home file (yours to edit)
    wishlist/               -- One file per wishlist item (state in frontmatter status:)
  .scout-cache/             -- Hook outputs (gitignored, regenerated every run)
  .scout-logs/              -- Run logs and usage-tracker.jsonl (gitignored)
```

`dreaming-proposals.md` is no longer seeded: self-improvements go in directly and are tested and undoable from the Changes tab. An older vault may still have one: runs apply the proposals already in it and write no new ones.

The assembled skill files are self-contained — they don't reference the plugin at runtime. You can customize them freely. Run `/scout-update` to bring in the latest phase modules — it merges them with your edits rather than overwriting.

## Customization

- **Edit skill files directly**: The assembled `SKILL.md`, `DREAMING.md`, and `RESEARCH.md` are yours to modify. Add checks, remove sections, change wording — they're plain markdown.
- **Change schedule**: Edit `~/Scout/.scout-state/schedule.yaml` (times, weekdays, on-miss policy per slot) — or use the Schedules tab in the Mac app — then check it with `scoutctl schedule validate`. `scoutctl schedule list-upcoming` shows the next fire times. A single job (the launchd agent `com.scout.schedule-tick`, or one crontab line on Linux) reads this file every 5 minutes, so there are no plists or cron times to edit.
- **Choose the model each slot runs on**: every scheduled run uses Opus unless you say otherwise. Give a slot its own model with `model: sonnet` in `schedule.yaml` (or in the Schedules tab in the Mac app), and set the default for every other run with `scoutctl model set-default sonnet` (stored as `models.default` in `scout-config.yaml`). A slot's own model wins, then `models.default`, then Opus; `SCOUT_MODEL` in the environment overrides all three for a manual run. Values are `opus`, `sonnet`, `haiku` (which follow the latest model in each family) or a full `claude-…` model ID. `scoutctl model show` lists what each slot will use and why. Each run's log starts with `=== model: … ===`, and `.scout-logs/run-outcomes.jsonl` records the model per run. A cheaper model uses less of your plan but may miss things Opus catches: try a light slot (a midday consolidation, say) first, and compare with the eval harness before switching a briefing.
- **Add KB files**: Create new project folders following the convention `projects/<name>/<name>.md`. Scout will pick them up on the next run.
- **Extend the ontology**: Add new entity types and relationships in `knowledge-base/ontology/schema.yaml`. The parser validates against this schema.
- **Steer research**: Research sessions work the Lab's threads (`knowledge-base/lab/<slug>/`). Comment on a thread, or put a `Q:` comment on one (`scoutctl lab comment <slug> --author <your handle> --text 'Q: …'`), and the next research session answers it. For something new, add an `idea:` or `research:` line to `inbox.md`: Scout adds it as a comment on a matching thread, or marks it `[for research]`, and a research session proposes a thread from it for you to approve.
- **Adjust cross-checks**: The cross-check logic in `SKILL.md` scales with connectors — add or remove verification points as needed.
- **Re-assemble**: After plugin updates, run `/scout-update` — it regenerates skill files from the new phase modules with a 3-way merge that keeps your edits, writing a `*.md.proposed-merge` sidecar for you to review wherever it can't merge safely.

## Design Philosophy

The principles that make Scout work:

### Source Equality

No single connector is treated as authoritative. A meeting transcript is a signal, not a fact. A Slack message is context, not ground truth. Everything gets verified against other sources before it becomes a KB entry or an action item.

### Verification Levels

KB content is tagged by confidence:

- No marker — verified by 2+ sources
- `[single-source]` — only one source, plausible but unverified
- `[unverified]` — mentioned but not corroborated
- `[stale]` — was accurate, hasn't been confirmed recently
- `[contradicted]` — sources disagree

This makes trust explicit. When you read the KB, you know exactly how much weight to give each piece of information.

### KB as Persistent Memory

The knowledge base isn't a log or a copy of your tools. It synthesizes information into a coherent picture — who's working on what, which projects are blocked, what decisions were made and why. Action items are ephemeral (regenerated each morning); the KB is permanent and evolving. The knowledge graph adds formal structure with typed entities and relationships queryable by the parser.

### Git as Foundation

Every change is committed. The history is the system's memory of its own evolution. Scout uses `git log` and `git diff` to detect what changed since the last run, avoid duplicate work, and provide an audit trail. If something goes wrong, you can always trace back to when and why.

### Feedback Loop

Scout sends notifications. You react with a thumbs-up or thumbs-down in Slack, mark an item useful or not useful with `scoutctl feedback`, or leave inline comments (`//==<< comment >>==//`) in KB files. Dreaming sessions process the feedback, identify patterns (action items that were always dismissed, KB entries that were always wrong), and feed those patterns into skill improvements. Future runs get better because past runs were evaluated.

### Depth Self-Check

Every KB audit must pass a gate: "Would the user learn something new from what I touched?" Touching a file to bump a timestamp doesn't count. Rewriting a paragraph to say the same thing in different words doesn't count. The audit must produce genuine insight or it doesn't get committed.

### Adaptive Cross-Checking

The more connectors you have, the more verification points each action item passes through. A 2-connector setup still produces useful results. A 7-connector setup produces thoroughly verified ones. The system adapts its verification depth to what's available rather than failing when a connector is missing.

### Budget-Aware Scheduling

The heartbeat system opportunistically triggers extra sessions (dreaming or research) when budget is available and work is pending, while the budget check prevents overspend. Rate limit detection triggers automatic backoff, and the usage tracker provides cost visibility.

## FAQ / Troubleshooting

**Reporting a bug.**
In Scout.app, use Help ▸ Export Diagnostics…; it shows you the whole file before you save it. Without the app, run `scoutctl diagnostics` (add `--json` for the full report). Either way the report holds versions, health checks and recent run outcomes, and leaves out your notes: no note text, note or folder names, secrets, tokens, transcripts or run logs. Scout hid the names and paths it could recognise. Read it through before attaching it to a public issue: it may still contain something only you'd recognise.

**Scout stopped running (it's gone quiet).**
Almost always, your Claude Code login has expired. Every scheduled run then fails within seconds, before it can tell you anything. Open Terminal and run:

```
claude auth login
```

The next scheduled run picks it up; nothing else needs reinstalling. Scout raises a desktop notification when this happens (at most once a day), and `/scout-status` and `scoutctl bootstrap doctor` both report it. Older installs only get those alerts after `/scout-update`, so if yours never warned you, upgrade too.

To stop it happening again, you can give scheduled runs a long-lived token instead of your login. **Those runs then can't use your claude.ai connectors** (Slack, Gmail, Calendar, Granola and the rest), so only do this if you don't rely on them:

```
scoutctl auth setup-token
```

It runs `claude setup-token`, which signs you in through your browser and prints a token that lasts a year, then asks you to paste that token. Where Scout stores it depends on the system:

- **macOS:** your login Keychain, as the item `scout-claude-oauth-token`.
- **Linux:** `~/.config/scout/claude-oauth-token`, readable only by you.

Either way it is outside your vault and never committed. Every scheduled run then passes it to Claude as `CLAUDE_CODE_OAUTH_TOKEN`, unless that variable is already set. If the Keychain is locked when a run starts, that run uses your login instead, and `scoutctl health` says so. On a host with no browser, run `claude setup-token` on another machine and pipe the token in with `scoutctl auth setup-token --stdin`.

- `scoutctl auth status` shows which sign-in scheduled runs use and when the token expires. `scoutctl bootstrap doctor` and `scoutctl health` warn in the token's last 30 days.
- `scoutctl auth clear` removes the token, and runs go back to your login.

Once a token is stored, `claude auth login` no longer fixes a failed run, because the token takes precedence. If a run reports that the stored token was rejected, run `scoutctl auth setup-token` again.

**My scheduled runs aren't firing.**
Run `scoutctl bootstrap doctor` first — it checks the schedule, the launchd agents or the crontab block, and that the `claude` path the runners use actually exists. On macOS, `launchctl list | grep com.scout` should show `com.scout.schedule-tick` and `com.scout.heartbeat`. On Linux, `crontab -l` should show the block between the `scout-managed` markers, and the cron service itself must be running (`systemctl status cron`, or `crond` or `cronie` on some systems); the doctor can't see that, but `.scout-logs/cron.log` appears in your Scout folder once cron has run the job. To put missing jobs back, run `scoutctl schedule install-all --force`. Make sure your machine is awake at scheduled times — launchd won't fire if the lid is closed (when it wakes, the latest run of each kind catches up if it was due in the last few hours). Check logs in `.scout-logs/` for errors from the last attempted run. If a log mentions a 401/403, see "Scout stopped running" above.

**Scout runs extra dreaming sessions too often (or not often enough).**
Those extra runs come from the heartbeat, which checks every 30 minutes and logs each decision to `.scout-logs/heartbeat.log`, e.g. `launched dreaming PID=4711 (dreaming_5h_since_last, trigger=signal_hours)`. The `trigger` says why: `signal_hours` means enough hours have passed since the last dreaming run, `dirty_tree` means the vault has uncommitted edits. Tune it with a `heartbeat:` block in `scout-config.yaml`, one key per line (the values below are the defaults):

```yaml
heartbeat:
  min_gap_minutes: 120          # 0–10080: minutes since any session before a launch
  off_peak_min_gap_minutes: 240 # 0–10080: the same floor inside the off-peak window
  dreaming_signal_hours: 4      # 1–720: hours since the last dreaming run that count as work
  research_min_gap_hours: 24    # 0–720: hours between heartbeat-launched research runs
  dirty_tree_triggers: true     # false: uncommitted vault edits no longer count as work
off_peak:
  start: 23                     # 0–24, in your configured timezone
  end: 6
```

Changes apply on the next heartbeat; nothing needs reinstalling. Scout's own state under `.scout-state/`, `.scout-logs/` and `.scout-cache/` never counts as an uncommitted edit. A value out of range, or a key the heartbeat does not know, keeps the default and shows up as a warning in `scoutctl bootstrap doctor` and in `heartbeat.log`.

**My runs keep getting skipped because of budget.**
If a session log ends with `=== Budget check: skipping this run ===`, the budget check is stopping it before Claude even starts. Diagnose with:

```
scoutctl budget check --verbose
```

This prints what you've spent in the current window and the threshold it's comparing against, e.g.:

```
[budget-check] budget OK — $4.10 spent (threshold: $8.34)
[budget-check] window: 5h, daily: $50.00, window budget: $10.42, skip at: $8.34
```

The threshold comes from the `budget:` block in `scout-config.yaml` (`scoutctl budget show` prints the effective values and where they came from):

- **window budget** = `daily_usd` × (`window_hours` ÷ 24) — the spend allowed in one rolling window (default: $50 × 5/24 = $10.42)
- **skip at** = window budget × (`skip_at_pct` ÷ 100) — sessions are skipped once window spend crosses this (default: 80% = $8.34)
- **backoff** — after a failed run, sessions wait `failure_backoff_minutes` (default 60)

With sessions averaging ~$4 each, the default leaves room for ~2 sessions per 5-hour window, so a busy morning (briefing + two consolidations) can skip one. For more headroom, raise the daily budget:

```
scoutctl budget set --daily-usd 100
```

In Scout.app, a run skipped for this is named on the Today page, with a button that raises the daily budget enough for the next run to start (it asks first). `scoutctl budget usage` shows the same figures: today's spend, and the window's spend against the threshold.

Re-run `scoutctl budget check --verbose` to confirm the new numbers. The change takes effect on the next scheduled run; no reassemble needed. (These limits are Scout's own estimate-based guard rails; your Claude plan's usage limits apply separately.)

**A connector stopped working.**
Reconnect it at [claude.ai/settings/connectors](https://claude.ai/settings/connectors) (or, for a local Claude Code plugin/MCP server, via `/mcp` in Claude Code). Run `/scout-status` to see which tools are currently available and which are returning errors.

**The KB is getting stale.**
Check run logs in `.scout-logs/`. Verify your schedule is active with `launchctl list | grep scout` or by checking cron with `crontab -l`. Run `/scout-status` to see file freshness — it reports the last-modified time for every KB file.

**I want to add a new connector.**
Connect it on claude.ai (or `gh auth login` for GitHub), add its key (`slack`, `calendar`, `email`, `linear`, `github`, `granola`, `fathom`, `drive`, `claude_sessions`, `telegram`) to `connectors.enabled` in `~/Scout/scout-config.yaml` — plus any input it needs under `connectors.inputs` (e.g. `user_slack_id`) — then run `/scout-update`. The upgrade reassembles your skill files to include that connector's phase modules, keeping your edits. For any other tool, run `/scout-connect` in Claude Code: see [Custom connectors](#custom-connectors).

**I want to customize the skill file.**
Edit `SKILL.md`, `DREAMING.md`, or `RESEARCH.md` directly in your Scout directory. `/scout-update` 3-way merges plugin improvements into your edited files; wherever it can't merge safely it leaves a `*.md.proposed-merge` sidecar for you to review instead of overwriting, and the rest of the upgrade still runs. Once the file is the version you want, `scoutctl bootstrap resolve SKILL.md` records it so later plugin changes merge into it. A skill file you never edited simply takes the new version; the plugin never overwrites your edits.

**How do I ask for research?**
Research sessions work the Lab's threads (`knowledge-base/lab/<slug>/`). Leave a comment on a thread, or a `Q:` comment on one (`scoutctl lab comment <slug> --author <your handle> --text 'Q: …'`), and the next research session answers it. To start something new, add an `idea:` or `research:` line to `inbox.md`. Scout adds it as a comment on a matching thread, or marks it `[for research]`; a research session then proposes a thread from it, which you approve or reject.

**How do I add personal tasks?**
Create a file in `knowledge-base/personal/task-<name>.md` with YAML frontmatter including `type: task`, `domain: personal`, `status: open`, and optionally `deadline`, `priority`, and `completion_signal`. Scout will surface these in daily action items.

**Can I use this without Obsidian?**
Yes. The KB is just markdown files with `[[wikilinks]]` between them. Obsidian provides the best reading experience — you get a graph view of how projects, people, and channels connect — but any markdown viewer or text editor works fine.

**Can multiple people use Scout on the same team?**
Each person runs their own Scout instance with their own KB. Scout is designed around individual context — your meetings, your messages, your action items. Team-wide knowledge sharing happens through your normal tools; Scout helps each person stay on top of what matters to them.

**How do I update the plugin?**
Run `/scout-update` in Claude Code. It refreshes the plugin from the marketplace (or `git pull`s a `~/scout-plugin` maintainer checkout), then upgrades your vault against it. Your configuration, KB and skill-file edits are preserved.

**Where do Scout's results show up? Do I get notified?**
Each run updates `~/Scout/action-items/action-items-YYYY-MM-DD.md` and the knowledge base (both readable in the Mac app or Obsidian). If Slack is connected, Scout also DMs you a short summary whenever something material changed — that DM is also where your 👍/👎 feedback goes. Telegram can carry the same summary, with or without Slack: see [`telegram-setup.md`](engine/scout/docs/connectors/telegram-setup.md). With neither, check the Mac app or the action-items file.

**What about costs?**
Run `/scout-status` to see the budget tracking section, or `scoutctl budget show`. The usage tracker logs every session's cost. The budget check automatically skips sessions when the rolling-window spend crosses the skip threshold. To inspect or adjust the limits, see *"My runs keep getting skipped because of budget"* above — the knobs are `daily_usd`, `window_hours`, `skip_at_pct` and `failure_backoff_minutes`, set with `scoutctl budget set`.

**How do I back up Scout, or move it to another computer?**
`scoutctl backup create` writes the whole Scout folder to one file, checks it, and leaves out keys and sign-ins. `scoutctl backup restore FILE` puts it back in an empty folder, sets up the scheduled jobs and lists what to sign in to again. The steps are in [Back up Scout, or move it to a new computer](https://github.com/Raven-Scout/Scout/blob/main/docs/moving-computers.md).

**How do I pause Scout?**
Run `scoutctl pause` in a terminal, or `scoutctl pause --until 2027-01-05` (also `12h`, `3d` or `2w`) to have it start again by itself. While it is paused no run starts, by schedule or by hand, and Scout sends no health alerts. A run that has already started finishes. `scoutctl resume` starts the schedule again: a run missed in the last few hours may start within minutes, and older ones are left out. `scoutctl pause --status` says whether it is paused, and so does `scoutctl health`.

**How do I uninstall / start over?**
Run `scoutctl uninstall` in a terminal. It shows what it will remove and asks first (`--dry-run` only shows it). It stops the scheduled jobs, then removes the plugin, the engine, the stored sign-in token and Scout's settings on this computer. It never deletes your Scout folder: every note and its history stay. Run the installer again to come back to the same folder; to start empty, move or rename the folder first. In the Mac app, quit Scout before you uninstall, and drag it to the Trash afterwards.

## What Scout runs, reads and sends

- **Runs.** Two launchd agents (`com.scout.schedule-tick`, `com.scout.heartbeat`), or two crontab lines on Linux, start headless `claude` sessions at the times in your schedule, plus extra ones when your budget allows and work is waiting, with `--permission-mode auto`. The plugin's hooks act inside those scheduled runs and inside a Scout folder; anywhere else they exit at once.
- **Reads.** Your tools, through the connectors you have connected in Claude, with your own authorizations.
- **Writes.** Files in your Scout folder (`~/Scout/` by default), committed to a local git repository on your machine. In your tools: the summary it sends you, and what you ask it to change, such as a Linear ticket or blocks on your calendar.
- **Sends to Claude.** What a session works on goes to Claude under your own Claude Code login, as with any Claude Code session.
- **Contacts on its own.** GitHub (`github.com`, `api.github.com`, `raw.githubusercontent.com`) for the update check and release notes; `astral.sh` and PyPI when installing the engine. Only if you turn them on, with your own tokens: the Linear API (`api.linear.app`), Slack's search API (`slack.com`) for event triggers, the Telegram Bot API (`api.telegram.org`) for notifications and replies, and an Agnes server you name (see above).
- **Sends to the Scout maintainers.** Nothing. There is no Scout server or account, and the plugin sends no analytics or telemetry.

## License & legal

Scout is open-source under the [MIT License](../LICENSE).

- **[Privacy Policy](../PRIVACY.md)** — Scout is local-first, the plugin and apps collect nothing, and your data stays on your machine. ([web version](https://raven-scout.github.io/Scout/privacy.html))
- **[Terms of Use](../TERMS.md)** — free, open-source, provided as-is. ([web version](https://raven-scout.github.io/Scout/terms.html))
- **[Security Policy](https://github.com/Raven-Scout/.github/blob/main/SECURITY.md)** · **[Code of Conduct](https://github.com/Raven-Scout/.github/blob/main/CODE_OF_CONDUCT.md)**

Scout is an independent project and is not affiliated with, endorsed by, or sponsored by Anthropic, Microsoft, or any other company.
