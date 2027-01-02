<div align="center">

<img src="docs/assets/scout-icon.svg" alt="Scout app icon" width="96" height="96">

# Scout

**A cited, permissioned knowledge graph your agents can query.**

Scout reads the tools you already work in (Slack, email, your calendar, tickets, pull requests, meeting notes), checks
them against each other, and gives you a short list each morning of what needs you. What it learns goes into plain notes
on your own computer, and each note says where its facts came from. You can search those notes, and so can the AI agents
you allow.

It's free and open source, and it runs on your own [Claude Code](https://docs.claude.com/claude-code) sign-in.
There is no Scout account and no Scout server.

[![Latest release](https://img.shields.io/github/v/release/Raven-Scout/Scout?label=release&color=2f6f4f)](https://github.com/Raven-Scout/Scout/releases/latest)
[![plugin-test](https://github.com/Raven-Scout/Scout/actions/workflows/plugin-test.yml/badge.svg?branch=main)](https://github.com/Raven-Scout/Scout/actions/workflows/plugin-test.yml)
[![Platform](https://img.shields.io/badge/app-macOS%2015.7%2B-555?logo=apple)](#requirements)
[![License: MIT](https://img.shields.io/github/license/Raven-Scout/Scout?color=blue)](LICENSE)

[**Download for Mac**](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg) ·
[Quick start](#quick-start) ·
[**Step-by-step guide, no coding needed**](docs/getting-started.md) ·
[Website](https://raven-scout.github.io/Scout/)

[Claude Duet](#claude-duet-your-vault-on-your-phone) ·
[Query it from your agents](#one-vault-across-your-agents-and-devices) ·
[The Lab](#the-lab-research-you-steer) ·
[How it works](#how-it-works) ·
[Docs](#documentation) ·
[For AI agents](#for-ai-agents-and-contributors) ·
[Changelog](plugin/CHANGELOG.md)

<br>

<img src="docs/assets/scout-replay.svg" alt="Replay of a real Scout run: it reads GitHub, Linear, Slack, Calendar and Gmail, writes four cited knowledge-base bullets, each citing one source, sends a 200,000 versus 100,000 row-cap conflict to the review queue as contradicted, updates the action items and commits" width="820">

<sub>A real Scout consolidation run, sped up: Claude Code on a demo vault of invented names and data, with its connectors
stubbed (<a href="docs/demo/record-replay.sh">how it was recorded</a>).</sub>

</div>

---

## What you wake up to

A list like this one, from the demo vault. The names and numbers are invented.

> **Send the gateway capacity numbers.** Priya asked again this morning, and she needs them before the 15:00 sync.
>
> **Decide the catalog quota.** Priya can't finish the launch plan without it, and your sources disagree: the tracker
> says 500 widgets per workspace, and Sam's reply in the launch thread says 1,000.

The second item is the point of Scout. It doesn't pick one of the two numbers for you. It writes down both, says where
each came from, and asks you.

Four words you'll meet on this page:

- **Run:** one short Claude Code session that Scout starts on your computer. A weekday has about eight on the schedule,
  plus a few extra when your budget allows. Each reads what changed in your tools and updates your notes.
- **Vault:** the folder where Scout keeps those notes and your daily lists, `~/Scout` by default. The notes are plain
  Markdown files that open in any editor or in Obsidian, and what each run changes is saved in git, so you can read it and
  undo it.
- **Connector:** the link between Claude and one of your tools, such as Gmail. You choose which ones Scout may read.
- **Agent:** another AI assistant, such as Claude Duet on your phone, that can read the vault if you let it.

> [!NOTE]
> Scout needs a **paid Claude plan**, and each run counts against your plan's usage like any other Claude Code session.
> There's no separate API key to set up.

## Quick start

You need a Mac with macOS 15.7 or later and a paid Claude plan. If you've never used Terminal, follow the
[step-by-step guide](docs/getting-started.md) instead: it covers the same steps, one screen at a time.

1. **Connect your tools to Claude** at [claude.ai/settings/connectors](https://claude.ai/settings/connectors). Any
   subset works.
2. **[Download `Scout.dmg`](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg)**, drag
   **Scout.app** into Applications and open it. It's signed and notarized.
3. **Follow the setup screens.** They check for Claude Code, and help you install it and sign in if you need to. Then
   they install Scout's engine, ask for your name, email, time zone and spending limits, list the tools they found so
   you can untick any, create your vault and schedule the runs.
4. **Choose "Run your first briefing now"** on the last screen. It works in the background, and the list appears in the
   app under **Action Items**.

After that, Scout runs by itself. The morning briefing starts at 8:00 on weekdays and 8:30 at weekends, and
[you can move any run](#a-day-with-scout).

### Without the app, or on Linux

Install [Claude Code](https://docs.claude.com/claude-code) and sign in first. Then this installs the Claude Code plugin
and the engine, asks its questions in the terminal, creates `~/Scout` and schedules the runs. You don't need Homebrew
or Python. A Mac without Apple's Command Line Tools is asked to install them first.

```bash
curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
```

On Linux the runs are started by cron, so it has to be installed and running. If your shell then can't find `scoutctl`,
add `~/.local/bin` to your `PATH`.

Then, in Claude Code, check that everything is healthy:

```text
/scout-status
```

Both ways install the **latest release**, never unreleased work on `main`: the marketplace entry pins the plugin to the
`stable` branch, which moves only when a release is published. Already set up from the terminal? Scout.app adopts the
existing install as-is and never modifies an install it didn't create. You can [read `install.sh`](install.sh) first.

### Requirements

| You need | Details |
|---|---|
| **Claude Code** | Installed and signed in. Each run is a headless `claude -p` session under your login. The Mac app helps you install it; the terminal install needs it there already. |
| **A paid Claude plan** | Max is recommended: a weekday is about eight scheduled runs, plus a few extra when your budget allows. Two limits keep usage in check: one on what Scout spends in any five hours, and one on each run. |
| **The Mac app** | macOS 15.7 or later. |
| **The engine** | macOS or Linux (the terminal install), with `git`. There's no Windows version; it can run in [WSL 2](docs/windows-wsl.md), which nobody has used day to day yet. |
| **Your tools** | Connected to Claude, for example at [claude.ai/settings/connectors](https://claude.ai/settings/connectors). Any subset works. GitHub is read through its own [`gh`](https://cli.github.com) command, signed in. |

### See what it finds before you install

One command shows what Scout finds before you connect a single tool. It reads three things already on your Mac: your
recent [Claude Code](https://docs.claude.com/claude-code) sessions, your git repos (new `TODO` lines and unmerged
branches) and your Markdown notes, including Obsidian vaults, Claude's memory files and files such as `TODO.md`. It
prints a ranked list, then asks Claude for a short briefing and writes a starter `~/Scout` folder. It needs
[`uv`](https://docs.astral.sh/uv/) and no connectors. The briefing uses a signed-in Claude Code; without one, `try`
builds the briefing from the local ranking instead and still writes the folder.

```bash
uvx --from 'git+https://github.com/Raven-Scout/Scout@stable#subdirectory=plugin/engine' scoutctl try
```

What leaves your machine: up to 80 short snippets of what it found (more than the list shows) go to Claude through your
own Claude Code sign-in, the same way Scout's scheduled runs do. Nothing goes to Scout's makers. Scout first removes your
home folder path, your account name (unless it is under three letters or a common word such as `admin` or `dev`) and
what it recognises as passwords, keys, tokens, email addresses and phone, card and social security numbers. It can miss
some, and it does not remove names, client names or other content. Add `--dry-run` to read the exact text Scout would
send, without sending or writing anything, or `--local-only` to send nothing. [The privacy policy](PRIVACY.md) lists
everything it reads.

The [terminal install](#without-the-app-or-on-linux) finishes the folder `try` wrote instead of starting over. On a
first install, with no installer options, it also runs `try` for you and asks before it sends anything to Claude.

## Claude Duet: your vault on your phone

Scout writes on your machine. Claude Duet, an always-on agent on the web and your phone, reads what it wrote. From a
chat you can search the vault, open a note, follow its links and ask what changed since yesterday.

Duet can also suggest changes. A new fact, a document, a note edit or a comment waits until you accept it with
`scoutctl inbox review`. Four small changes to today's list don't wait: marking an item done, snoozing it, and setting a
time estimate or a time block. Scout makes those itself, up to a daily limit, and you can undo each one with
`scoutctl inbox revert`.

This is what Duet gets back when it opens a note. It is real `scoutctl query` output, the same verbs the MCP server
serves, run against the demo vault that [`docs/demo/build-demo-vault.sh`](docs/demo/build-demo-vault.sh) builds. The
note's names and numbers are invented.

```console
$ scoutctl query get catalog-quota --as duet --text
knowledge-base/projects/widgets/knowledge/catalog-quota.md
last_updated: 2026-12-17T08:00:00+00:00  last_verified: None

# Catalog quota

The widget catalog needs a per-workspace limit before general availability. [[people/priya|Priya]] asked for one on 2026-12-16.

## Current limit

- 500 widgets per workspace, per the tracker (PROJ-1207). [contradicted]
- 1,000 widgets per workspace, per [[people/sam|Sam]]'s reply in the launch thread on 2026-12-16. [contradicted]

The two sources disagree. The question is in the [[knowledge-base/review-queue|review queue]] until Alex decides.
```

Duet sees only what you allow: each agent has its own token and its own privacy view, and every read is logged with
its name. Scout's side has been in releases since v0.18.28. Duet itself is Anthropic's research preview; any other
client that takes a custom MCP connector works too. You run the server yourself, on your Mac through Tailscale Funnel
or on a small host, and add it to Claude as a custom connector: [the setup guide](docs/mcp-server.md).
[How it fits together](#one-vault-across-your-agents-and-devices).

## The Lab: research you steer

Scout's research is a few long-lived **threads**, each one a question it keeps working on across many runs. The app's
Lab tab shows each thread's question, what Scout understands so far, its open questions, the evidence behind it and a
timeline of what each run did.

- **You choose what it studies.** Scout proposes threads, a few at a time, and researches only the ones you approve.
  Pause, resume, close or reopen any of them.
- **Steer it with a comment.** Comment on a whole thread or on one open question, or start a comment with `Q:` to add
  a question. The next research run starts with your comments and replies to each with what it did. If the run's budget
  ends first, the rest wait for the next one.
- **It shows its reasoning.** Each run rewrites the thread's current understanding, moves questions from open to
  answered with the reason, and cites the notes it relied on.
- **Small experiments, only if you allow them.** Experiments are off until you turn them on. Then Scout can plan a
  small one to settle a question and run it in a sandbox, under a cost cap, hours after it announces it, and you can
  veto or stop it. Experiments need a Mac.
- **Plain files.** A thread is a folder of Markdown in your vault, and every change to it is in git.

<sub>Example thread: *"Which retrieval approach holds up as my notes grow?"*</sub>

### The Changes tab: every change it makes to itself

When Scout changes its own instructions or scripts, the app's Changes tab gets a card: what changed, why in plain
words, whether the change is helping, and the diff. **Undo** queues the undo for the next evening run. Scout is told to
wait for your OK, on that tab, before it changes what it may do on its own. If it makes such a change without asking, the
tab flags it afterwards.

## Why Scout

| Your work today | What Scout does about it |
|---|---|
| **It's scattered.** The thing that matters is half in a Slack thread, half in an email, and the rest in a ticket. | Reads every tool you've connected and puts the pieces together into one list. |
| **It goes stale.** Notes are out of date a week later; the tracker says "done" while the pull request is still open. | Rechecks through the day, and keeps project pages to a one-screen summary. A nightly pass tidies one that has grown too long. |
| **Summaries sound sure.** An AI summary reads the same whether three sources agree or one person said it once. | Cross-checks before it writes. In its notes, a claim that only one source backs, or that two sources dispute, is marked (`single-source`, `contradicted`, …). No marker is meant to say that two or more sources agree. When two sources conflict, Scout records both and puts the question in a review queue for you instead of picking one. |

## What you get

<table>
<tr>
<td width="50%" valign="top">

### ✅ A list you can trust
No single tool is taken at its word. A meeting invite is checked against the transcript, a ticket against its pull
request. Behind each item is a note that says where it came from.

</td>
<td width="50%" valign="top">

### 📁 A knowledge base you own
People, projects and decisions become linked Markdown in `~/Scout`. One-screen project pages, with the detail in
cited notes. Open it in any editor or in Obsidian.

</td>
</tr>
<tr>
<td valign="top">

### 🔁 Undo what it wrote
The vault is a git repository. What a run changes is saved with a readable message, including changes to Scout's own
instructions, and `git revert` takes any of it back. It can't take back a message already sent.

</td>
<td valign="top">

### 🌙 It reviews its own day
Evening "dreaming" runs read your 👍 and 👎 in Slack, log Scout's mistakes and change its instructions, then watch
whether each fix held. [Not all of them do](https://raven-scout.github.io/Scout/writing/mistake-log-analysis.html), and
Scout publishes the figures.

</td>
</tr>
<tr>
<td valign="top">

### 🖥️ A menu-bar app
Scout.app shows today's list, what's running and whether anything needs you. It alerts you when runs stop working, for
example when your sign-in expires. It tells you when an update is ready, and one click updates the app and its engine.

</td>
<td valign="top">

### 🎛️ Your model, your budget
Pick Opus, Sonnet or Haiku for each scheduled run. Set how much Scout may spend in any five hours and on each run. The
amounts are Scout's own estimates. After a failed run it waits before trying again, and if you reach your plan's limit,
later runs pause until it resets.

</td>
</tr>
<tr>
<td valign="top">

### 🔒 Private by design
Notes, logs and settings stay on your machine. Mark a note private or local-only, and privacy checks run before every
commit. Scout sends the project nothing unless you turn on a small weekly count. Details in [PRIVACY.md](PRIVACY.md).

</td>
<td valign="top">

### 💬 Work through it with you
In Claude Code, `/scout-work` walks through today's items and acts only when you say yes. `/scout-ask` answers
questions from your notes.

</td>
</tr>
<tr>
<td valign="top">

### 🔬 Research you steer
Long-lived research threads in the Lab. Scout proposes them, works only the ones you approve, and answers your
comments first. [More](#the-lab-research-you-steer).

</td>
<td valign="top">

### 🗺️ Every change it makes to itself
The Changes tab lists each change Scout makes to itself, why, whether it's helping, and an undo.
[More](#the-changes-tab-every-change-it-makes-to-itself).

</td>
</tr>
</table>

## A day with Scout

These are the default times. You can move them, pick each run's model, or turn runs off, in the app or in
`~/Scout/.scout-state/schedule.yaml`. Scout can't run while your machine is asleep. When it wakes, Scout catches up on the
latest run of each kind if it was due in the last few hours (four for a weekday briefing), and skips the rest. It also
starts a few extra evening-review or research runs when your budget allows.

| When | Run | What it does |
|---|---|---|
| 08:00 weekdays · 08:30 weekends | **Morning briefing** | Reads every connected tool and the knowledge base, cross-checks them, and writes today's action items. |
| 13:00 · 17:00 · 19:00 weekdays | **Consolidation** | Looks only at what changed since the last run (a reply, a merged pull request, a moved meeting) and updates the list. |
| 14:00 weekdays | **Research** | Answers your comments in the Lab, then moves one or two of your approved research threads forward from the web, docs and your tools. |
| 18:30 · 22:00 daily, and 07:00 weekends | **Dreaming** | Processes your feedback, logs mistakes and improves Scout's own instructions; each change shows up in the app's Changes tab. |
| Whenever you like | **You, in Claude Code** | `/scout-work`, `/scout-plan`, `/scout-ask` and `/scout-status`. See [commands](#commands). |

After each run you can get a short summary as a Slack DM. In Slack, reply 👎 with a one-line fix, and the next dreaming
run reads it. Telegram works for summaries too, but
[setting it up](plugin/engine/scout/docs/connectors/telegram-setup.md) needs a terminal.

## One vault, across your agents and devices

Scout is the engine behind and across your agents: a knowledge graph and query layer above any one agent's memory, not
another memory store. Scout's scheduled runs keep the vault current on your machine. Your other agents read it and can
suggest changes, from whichever device you're on.

**Claude Duet is the first always-on agent to work this way.** From the web or a phone, Duet searches the notes you
let it see, reads them, follows their links, asks what changed since yesterday, and suggests edits, all over MCP.

```mermaid
flowchart LR
    runs["Scout's scheduled runs<br/>on your machine"]
    vault[("Your vault<br/>Markdown + git")]
    server["scoutctl mcp serve<br/>a token and a view per agent"]
    duet["Claude Duet<br/>web, phone"]
    clis["Agent CLIs<br/>scoutctl query"]
    inbox["The agent's inbox"]

    runs -- "write" --> vault
    vault --> server
    vault --> clis
    server -- "search, get, links, changes" --> duet
    duet -- "propose" --> inbox
    inbox -- "you accept<br/>(small list changes go straight in)" --> vault
```

| | What a connected agent can do |
|---|---|
| **Read** | `info`, `search`, `get`, `links`, `list`, `related` and `changes`: find a person or project, read its note, follow what it links to, see what changed since a date. |
| **Propose** | `propose_note_edit`, `propose_observation`, `propose_document` (a whole document in one go) and `propose_task_update`. New facts, documents, note edits and comments wait in that agent's own inbox until you accept them with `scoutctl inbox review`. Marking an item on today's list done, snoozing it, or setting its estimate or time block happens without asking, up to a daily limit, and `scoutctl inbox revert` undoes it. |
| **See only its own view** | Each agent reads through its own delegate view, set under `privacy.delegates`. It sees private notes only if you allow that for that agent. Every read is logged with the agent's name. |

The query interface comes in two forms over the same verbs. `scoutctl query` is the CLI another agent calls, with
versioned JSON and stable exit codes. `scoutctl mcp serve` offers the same verbs as a remote MCP server you run
yourself, added to Claude as a custom connector, with one token per agent. There's still no Scout server: you host it.

> [!NOTE]
> **Status: released, self-hosted.** The query CLI, the MCP server, browsing and proposals are in every release since
> v0.18.28. Setting it up takes a few steps: [`docs/mcp-server.md`](docs/mcp-server.md) for the server and Duet,
> [`docs/query-cli.md`](docs/query-cli.md) for the CLI. The server runs from an engine of its own, which
> `/scout-update` and the app don't update; after an upgrade, run its setup script again, and
> `scoutctl bootstrap doctor` warns while the two differ.

## How it works

```mermaid
flowchart TB
    you(("You"))
    sched["launchd or cron<br/>tick every 5 min"]
    app["Scout.app<br/>apps/macos"]
    engine["scoutctl engine<br/>plugin/engine"]
    session["Scout session<br/>claude -p, your sign-in"]
    tools["Your tools<br/>Slack, Gmail, Calendar, Linear,<br/>GitHub, Drive, meeting notes"]
    vault[("~/Scout vault<br/>Markdown + git")]
    notify["Summary<br/>Slack DM, Telegram,<br/>desktop alert"]

    sched --> engine
    app -- "scoutctl" --> engine
    engine -- "launches" --> session
    session -- "MCP, gh<br/>(mostly reads)" --> tools
    session -- "read, write, commit" --> vault
    session --> notify
    app -- "reads" --> vault
    you --> app
    you -- "Obsidian or any editor" --> vault
```

- **The plugin** ([`plugin/`](plugin)) holds the slash commands, skills, hooks, and the *phase modules*: small Markdown
  instructions that setup assembles into self-contained "brain files" (`SKILL.md`, `DREAMING.md`, `RESEARCH.md`) in
  your vault, matched to the tools you connected. You can edit them; upgrades three-way merge instead of overwriting.
- **The engine** ([`plugin/engine/`](plugin/engine)) is `scoutctl`, a Python CLI. It installs the vault and the
  schedule, dispatches runs, enforces the budget, checks privacy at commit time, and reports run health.
- **A session** is one unattended Claude Code run. It reads your tools and saves what it
  writes to the vault in git. It can also send you the summary, and change a Linear ticket when you ask it to.
- **The app** ([`apps/macos/`](apps/macos)) is a SwiftUI menu-bar app that reads the vault and drives the engine
  through `scoutctl`. It is optional: the terminal install runs the same engine and schedule.

The full C4 model (context, containers, components, deployment and one scheduled run) is in
[`docs/architecture/`](docs/architecture/README.md).

### Works with

Slack · Gmail · Google Calendar · Google Drive · Linear · GitHub · Granola · Fathom, plus your local Claude Code
sessions. Scout can also draft a **custom connector** for another tool you've connected to Claude Code
(`/scout-connect`). It's meant to pick only tools that read, not ones that send, post, create, update or
delete; look the draft over before you accept it. WhatsApp and Google Messages are in the list below, but Scout's runs
don't read them yet. The list is [`plugin/engine/scout/connectors.yaml`](plugin/engine/scout/connectors.yaml).

### Runtimes

Scout's scheduled runs run on Claude Code. Other agents can read the vault today, but none of them runs Scout yet.

| Agent | Reads your vault | Runs Scout's scheduled runs |
|---|---|---|
| **Claude Code** | Yes | Yes |
| **Claude Duet** (Anthropic's research preview) | Yes, over MCP, and proposes changes | No: it reads the vault, it doesn't keep it |
| **Antigravity CLI** | Yes, with `scoutctl query` | Not yet. The adapter is in releases, but every run is refused until a run's own copy of agy can sign in ([#911](https://github.com/Raven-Scout/Scout/pull/911), draft). It will start with research runs only. |
| **Codex CLI, Gemini CLI** | Yes, with `scoutctl query` | Not yet. Both can be set up as previews, but Scout refuses every run until its safety checks are proven to hold in them. |
| **Any other agent that runs a command** | Yes, with `scoutctl query` | No |

`scoutctl query` gives any of them the same read verbs as Duet, as versioned JSON, through the same privacy views. The
evidence behind each row is in [`docs/runtimes.md`](docs/runtimes.md).

### Commands

| In Claude Code | What it does |
|---|---|
| `/scout-status` | Config, last runs, knowledge-base health, budget, changes waiting for your OK. |
| `/scout-work` | Walk through today's items one at a time, with a draft for each, and act only on your yes. |
| `/scout-plan` | Plan the day on a 15-minute grid and add calendar blocks after you approve. |
| `/scout-ask` | Answer a question from the knowledge base, checking live tools only when the record is stale. |
| `/scout-connect` | Add or remove a custom connector. |
| `/scout-update` | Upgrade the plugin and your vault without overwriting your edits. |
| `/scout-briefing` · `/scout-consolidation` · `/scout-dream` · `/scout-research` | Start a run now, in the background. |
| `/scout-meta-review` | Audit Scout itself: are runs happening, are mistakes trending down, are its self-improvements landing? |

In a terminal, `scoutctl --help` lists the engine's commands; `scoutctl bootstrap doctor` and `scoutctl health` are the
first stops when something looks wrong.

## FAQ

<details>
<summary><b>What does it cost?</b></summary>

Scout is free and MIT licensed. Its runs use your Claude plan's usage, like any other Claude Code session. Two limits
keep that in check (`scoutctl budget show`): one on what Scout spends in any five hours, worked out from the daily budget
you set, and one on each run. They're Scout's own estimates, so a day can still come out above or below that budget. You
can move any run to a cheaper model.
</details>

<details>
<summary><b>Does my data go to you?</b></summary>

No. There is no Scout account or server. The one thing you can choose to share is a weekly count that Scout is in use:
a random ID and the version number, off unless you turn it on (`scoutctl telemetry`). To do its work, Scout sends content from your tools to Claude
under your own Claude account, and reads your tools under your own sign-ins. On top of that, the Mac app checks
GitHub for updates about once an hour while it's open, and, only if you turn on sharing, the folders you choose upload to the place you link.
Scout's website counts page views anonymously, without cookies. See [PRIVACY.md](PRIVACY.md).
</details>

<details>
<summary><b>Do I need the Mac app?</b></summary>

No. The terminal install runs the same engine and the same schedule. The app adds the menu-bar panel, pages for
today's list, your notes and Scout's health, settings, and updates with one click.
</details>

<details>
<summary><b>What about Linux and Windows?</b></summary>

The app is macOS only (15.7 or later). The engine runs on Linux through the terminal install, scheduled with cron. On
Linux, scheduled runs aren't sandboxed by default, and Lab experiments don't run. There's no Windows version. The
engine can run in Windows' own Linux, [WSL 2](docs/windows-wsl.md), but nobody has used that day to day yet.
</details>

<details>
<summary><b>Scout has gone quiet. What now?</b></summary>

Almost always your Claude Code sign-in has expired. In the app, open **Settings ▸ Engine** and choose **Sign in to Claude
again**. Without the app, run `claude auth login`. The next run picks it up. There is also a sign-in that lasts a year,
`scoutctl auth setup-token`, but runs that use it can't read the tools you connected at claude.ai, such as Slack, Gmail
and Calendar, so most people shouldn't. For anything else, start with `scoutctl bootstrap doctor`. More in the plugin's [troubleshooting FAQ](plugin/README.md#faq--troubleshooting).
</details>

<details>
<summary><b>How do I back it up, or move to a new computer?</b></summary>

`scoutctl backup create` writes your Scout folder to one checked file, without your keys and sign-ins. On the new
computer the installer takes that file, sets everything up and lists what to sign in to again. See
[Back up Scout, or move it](docs/moving-computers.md).
</details>

<details>
<summary><b>Can I pause it, or remove it?</b></summary>

Yes, both from a terminal. `scoutctl pause` stops every run until you run `scoutctl resume`, or until a date you give it
(`scoutctl pause --until 2027-01-05`). `scoutctl uninstall` shows what it will remove, asks, then stops the scheduled jobs
and takes Scout off your computer. It never deletes your Scout folder: every note stays.
</details>

<details>
<summary><b>Do I need Obsidian?</b></summary>

No. The knowledge base is plain Markdown with `[[wikilinks]]`. Obsidian gives you a graph view, but any editor works.
If you already have notes there, `scoutctl kb import <folder>` [copies them in](docs/importing-notes.md).
</details>

<details>
<summary><b>I installed from <code>Raven-Scout/scout-plugin</code>. Do I need to do anything?</b></summary>

No. This repository *is* scout-plugin, renamed to `Raven-Scout/Scout` when the macOS app moved in, and GitHub
redirects the old name, so `/scout-update` keeps working. The app's pre-move repository, issues and releases are
archived at [`Raven-Scout/scout-app-legacy`](https://github.com/Raven-Scout/scout-app-legacy).
</details>

## Documentation

| Read this | For |
|---|---|
| [Getting started](docs/getting-started.md) | The step-by-step guide for people who don't code: setup, daily use, what Scout can see, and how to stop it. |
| [Website](https://raven-scout.github.io/Scout/) | The short tour. |
| [`plugin/README.md`](plugin/README.md) | The full reference: install options, session types, connectors, knowledge graph, budget, customization, troubleshooting. |
| [`apps/macos/README.md`](apps/macos/README.md) | The Mac app: features, settings, updates, building from source. |
| [`docs/architecture/`](docs/architecture/README.md) | C4 diagrams of the plugin and engine. |
| [`plugin/CHANGELOG.md`](plugin/CHANGELOG.md) · [`apps/macos/CHANGELOG.md`](apps/macos/CHANGELOG.md) | What changed in each release. |
| [`docs/superpowers/specs/`](docs/superpowers/specs) | Design specs behind the larger features. |
| [PRIVACY.md](PRIVACY.md) · [TERMS.md](TERMS.md) | What Scout does with your data, and the terms of use. |

## For AI agents and contributors

New here? Start with [CONTRIBUTING.md](CONTRIBUTING.md), the short version of this section.

This repo ships two artifacts from one version. **Work in the subtree that owns the change, and read its `CLAUDE.md`
first**: they use different languages, test runners and release steps. The root [`CLAUDE.md`](CLAUDE.md) holds the
rules that span both.

| Path | What it is | Language | Read first |
|---|---|---|---|
| [`plugin/`](plugin) | Claude Code plugin: commands, skills, hooks, phase modules, templates | Markdown, Bash | [`plugin/CLAUDE.md`](plugin/CLAUDE.md) |
| [`plugin/engine/`](plugin/engine) | The `scoutctl` engine | Python 3.11+ | [`plugin/CLAUDE.md`](plugin/CLAUDE.md) |
| [`apps/macos/`](apps/macos) | Scout.app, the menu-bar app | Swift, SwiftUI | [`apps/macos/CLAUDE.md`](apps/macos/CLAUDE.md) |
| [`docs/`](docs) | The website (`index.html`), architecture, specs and plans | HTML, Markdown | [`docs/README.md`](docs/README.md) |
| [`scripts/`](scripts) | `release.sh` and the self-update e2e harness | Bash | [`scripts/e2e/self-update/README.md`](scripts/e2e/self-update/README.md) |
| [`.claude-plugin/marketplace.json`](.claude-plugin/marketplace.json) | The marketplace manifest. It lives at the repo root. | JSON | [`CLAUDE.md`](CLAUDE.md) |

**Run only the tests your change affects.** CI runs the full matrix and is the gate.

```bash
# Engine (from plugin/engine)
uv venv --python 3.12 && uv pip install -e ".[dev]"
.venv/bin/pytest tests/unit/test_<area>.py               # the tests for what you touched
.venv/bin/ruff check scout tests && .venv/bin/ruff format --check scout tests
.venv/bin/mypy scout
.venv/bin/python -m scout.scripts.versioning check      # one version across every file

# App (from apps/macos; needs Xcode 26 or newer)
xcodebuild test -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/<SuiteName>
```

**Rules that break things when ignored:**

- **One version, one tag, one release.** The app and the plugin share one `X.Y.Z`, tagged `vX.Y.Z` and cut with
  `scripts/release.sh`. `versioning check` (CI: `plugin-lint` and `contract`) fails on drift. Never create `app/v*`
  or `plugin/v*` tags.
- **Contract artifacts are generated, never hand-edited.** The connector roster and the schedule snapshot each have one
  canonical file under `plugin/engine/scout/`, and the app holds byte copies that `contract.yml` compares. The JSON
  contract fixtures (`plugin/engine/tests/fixtures/contract/`) have no app copy at all: the app's test target bundles
  that folder, and `contract.yml` regenerates them and fails if one is stale. Never edit a `*.snapshot.json` or a
  generated fixture by hand. The steps are in [`CLAUDE.md`](CLAUDE.md).
- **`.claude-plugin/marketplace.json` lives at the repo root** and pins the plugin to the `stable` branch. Everything
  the plugin needs at runtime must stay under `plugin/`.
- **A change that spans both subtrees lands as one commit**, with `contract.yml` as the gate.
- **This repo is public.** Fixtures and examples use the shared stand-ins (`Alex`, `Priya`, `Sam`, `PROJ-1234`,
  `example-org/<repo>`), never real people, companies or identifiers.
- **A new behavioural rule in `plugin/phases/`** should come with an eval seed; the PR template asks.

<details>
<summary><b>For maintainers: cutting a release</b></summary>

<br>

Every release is one GitHub release tagged `vX.Y.Z`, cut with `scripts/release.sh prepare` and then `finalize`.
Publishing it fast-forwards the `stable` branch, which marketplace installs read. Release candidates
(`vX.Y.Z-rc.N`, cut with `rc` from `release/vX.Y.Z`) never move it. The earlier `plugin/vX.Y.Z` and `app/vX.Y.Z` tags
are history.

Before merging the release PR, the maintainer runs these locally on their own Claude login. CI never runs them,
because they spend model usage. `release.sh prepare` prints each step.

1. **KB-writing gate (blocking).** `plugin/scripts/eval.sh kb-gate` runs one consolidation session (Sonnet; `--opus`
   for Opus) on a throwaway copy of a synthetic vault, feeds it a day of new signals about one project, and fails if
   the run broke the project's front page:
   - `kb structure` no longer shows the folder ✓;
   - the front page grew by more than 512 bytes (`--max-growth N`);
   - the new facts didn't land in the project's `knowledge/` notes, cited to a URL or to an existing source or
     meeting note;
   - the front page gained narration, a dated or "update" bullet, a new paragraph, or a bullet over the 300-character
     cap.

   Exit 0 is a pass, 1 a fail, 2 a run that couldn't be scored, 3 a void run: the session had a call refused and
   then did nothing (no commit, no file written), so rerun it; it is not a verdict on the release, and the report's
   `void` lists the refused calls. Paste the JSON report it prints (also saved as
   `kb-gate-report.json` in the result dir) into the release PR, check that the commit it names is the release
   branch's head, and don't merge on a fail. `plugin/scripts/eval.sh kb-score <result dir>/vault` re-scores a kept run
   without starting a session.
2. **Agent-behaviour eval (a reminder, not a gate).** `plugin/scripts/eval.sh run <scenarios>`, or
   `plugin/scripts/eval.sh compare <scenarios> --base <last tag>` when `plugin/phases/` changed. Paste the summary
   into the release PR. On a minor release (`X.Y.0`), also re-baseline: `plugin/scripts/eval.sh baseline record
   --many` writes `plugin/engine/tests/eval/baselines/vX.Y.json` and compares it with the previous minor release's.
   Commit the file and paste the comparison into the release PR. See
   [`plugin/engine/tests/eval/README.md`](plugin/engine/tests/eval/README.md).
3. **Headless self-update rehearsal (not a gate).** The **e2e-self-update** workflow starts by itself on every push to
   `release/vX.Y.Z`: in a throwaway Linux container, the last release updates itself to the branch. Its `e2e` check
   shows on the release PR, which has a checkbox for it. To run it locally:
   `scripts/e2e/self-update/run.sh --from <last tag> --to release/vX.Y.Z`. See
   [`scripts/e2e/self-update/README.md`](scripts/e2e/self-update/README.md).
4. **First install on a clean Mac (not a gate).** The **clean-mac-install** workflow starts by itself on every push to
   `release/vX.Y.Z`: on one of GitHub's throwaway Macs, the app's own installer sets up the previous release's engine
   with the real Claude Code, then upgrades it to the branch's. It doesn't sign in or click through setup.

</details>

## Community and license

| Where | Best for |
|---|---|
| [Discussions](https://github.com/Raven-Scout/Scout/discussions) | Questions about setup ([Q&A](https://github.com/Raven-Scout/Scout/discussions/categories/q-a)), rough ideas, and showing what you built with Scout. |
| [Issues](https://github.com/Raven-Scout/Scout/issues) | Bugs and concrete feature requests. |
| [Security policy](https://github.com/Raven-Scout/.github/blob/main/SECURITY.md) | Reporting a vulnerability privately. Please don't open a public issue for one. |
| [Pull requests](https://github.com/Raven-Scout/Scout/pulls) | Fixes and features. Read [For AI agents and contributors](#for-ai-agents-and-contributors) first. |
| [Code of conduct](https://github.com/Raven-Scout/.github/blob/main/CODE_OF_CONDUCT.md) | How we work together. |

Scout is [MIT licensed](LICENSE). See also [PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md).
Scout is an independent project and is not affiliated with, endorsed by or sponsored by Anthropic or any other company.
