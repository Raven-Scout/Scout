# Going further with Scout

The reference behind the short [README](../README.md): the schedule, what each part does, reading your notes from other
agents, research threads, supported tools and commands. The [website](https://raven-scout.github.io/Scout/how-it-works.html)
has the same tour with pictures.

[A day with Scout](#a-day-with-scout) ·
[What you get](#what-you-get) ·
[The Lab](#the-lab-research-you-steer) ·
[Claude Duet](#claude-duet-your-vault-on-your-phone) ·
[Other agents](#one-vault-across-your-agents-and-devices) ·
[How it works](#how-it-works) ·
[Commands](#commands) ·
[Try it before you connect anything](#see-what-it-finds-before-you-install)

Four words you'll meet here:

- **Run:** one short Claude Code session that Scout starts on your computer. A weekday has about eight on the schedule,
  plus a few extra when your budget allows. Each reads what changed in your tools and updates your notes.
- **Vault:** the folder where Scout keeps those notes and your daily lists, `~/Scout` by default. The notes are plain
  Markdown files that open in any editor or in Obsidian, and what each run changes is saved in git, so you can read it and
  undo it.
- **Connector:** the link between Claude and one of your tools, such as Gmail. You choose which ones Scout may read.
- **Agent:** another AI assistant, such as Claude Duet on your phone, that can read the vault if you let it.

## A day with Scout

These are the default times. You can move them, pick each run's model, or turn runs off, in the app or in
`~/Scout/.scout-state/schedule.yaml`. Scout can't run while your machine is asleep. When it wakes, Scout catches up on the
latest run of each kind if it was due in the last few hours (four for a weekday briefing), and skips the rest. It also
starts a few extra evening-review or research runs when your budget allows.

| When | Run | What it does |
|---|---|---|
| 08:00 weekdays · 08:30 weekends | **Morning briefing** | Reads every connected tool and the knowledge base, cross-checks them, and writes today's action items. |
| 11:00 · 13:00 · 17:00 · 19:00 weekdays | **Consolidation** | Looks only at what changed since the last run (a reply, a merged pull request, a moved meeting) and updates the list. |
| 14:00 weekdays | **Research** | Answers your comments in the Lab, then moves one or two of your approved research threads forward from the web, docs and your tools. |
| 18:30 · 22:00 daily, and 07:00 weekends | **Dreaming** | Processes your feedback, logs mistakes and improves Scout's own instructions; each change shows up in the app's Changes tab. |
| Whenever you like | **You, in Claude Code** | `/scout-work`, `/scout-plan`, `/scout-ask` and `/scout-status`. See [commands](#commands). |

After each run you can get a short summary as a Slack DM. In Slack, reply 👎 with a one-line fix, and the next dreaming
run reads it. Telegram works for summaries too, but
[setting it up](../plugin/engine/scout/docs/connectors/telegram-setup.md) needs a terminal.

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
commit. The app and engine send no analytics. Details in [PRIVACY.md](../PRIVACY.md).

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

## Claude Duet: your vault on your phone

Scout writes on your machine. Claude Duet, an always-on agent on the web and your phone, reads what it wrote. From a
chat you can search the vault, open a note, follow its links and ask what changed since yesterday.

Duet can also suggest changes. A new fact, a document, a note edit or a comment waits until you accept it with
`scoutctl inbox review`. Four small changes to today's list don't wait: marking an item done, snoozing it, and setting a
time estimate or a time block. Scout makes those itself, up to a daily limit, and you can undo each one with
`scoutctl inbox revert`.

This is what Duet gets back when it opens a note. It is real `scoutctl query` output, the same verbs the MCP server
serves, run against the demo vault that [`docs/demo/build-demo-vault.sh`](demo/build-demo-vault.sh) builds. The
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
its name. Scout's side has been in releases since v0.18.28. Duet comes with Pro, Max, Ultra and Team
plans, though not yet in the EEA, UK or Switzerland; any other client that takes a custom MCP connector works too. You run the server yourself, on your Mac through Tailscale Funnel
or on a small host, and add it to Claude as a custom connector: [the setup guide](mcp-server.md).
[How it fits together](#one-vault-across-your-agents-and-devices).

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
> v0.18.28. Setting it up takes a few steps: [`docs/mcp-server.md`](mcp-server.md) for the server and Duet,
> [`docs/query-cli.md`](query-cli.md) for the CLI. The server runs from an engine of its own, which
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

- **The plugin** ([`plugin/`](../plugin)) holds the slash commands, skills, hooks, and the *phase modules*: small Markdown
  instructions that setup assembles into self-contained "brain files" (`SKILL.md`, `DREAMING.md`, `RESEARCH.md`) in
  your vault, matched to the tools you connected. You can edit them; upgrades three-way merge instead of overwriting.
- **The engine** ([`plugin/engine/`](../plugin/engine)) is `scoutctl`, a Python CLI. It installs the vault and the
  schedule, dispatches runs, enforces the budget, checks privacy at commit time, and reports run health.
- **A session** is one unattended Claude Code run. It reads your tools and saves what it
  writes to the vault in git. It can also send you the summary, and change a Linear ticket when you ask it to.
- **The app** ([`apps/macos/`](../apps/macos)) is a SwiftUI menu-bar app that reads the vault and drives the engine
  through `scoutctl`. It is optional: the terminal install runs the same engine and schedule.

The full C4 model (context, containers, components, deployment and one scheduled run) is in
[`docs/architecture/`](architecture/README.md).

### Works with

Slack · Gmail · Google Calendar · Google Drive · Linear · GitHub · Granola · Fathom, plus your local Claude Code
sessions. Scout can also draft a **custom connector** for another tool you've connected to Claude Code
(`/scout-connect`). It's meant to pick only tools that read, not ones that send, post, create, update or
delete; look the draft over before you accept it. WhatsApp and Google Messages are in the list below, but Scout's runs
don't read them yet. The list is [`plugin/engine/scout/connectors.yaml`](../plugin/engine/scout/connectors.yaml).

### Runtimes

Scout's scheduled runs run on Claude Code. Other agents can read the vault today, but none of them runs Scout yet.

| Agent | Reads your vault | Runs Scout's scheduled runs |
|---|---|---|
| **Claude Code** | Yes | Yes |
| **Claude Duet** (on Pro, Max, Ultra and Team plans, not yet in the EEA, UK or Switzerland) | Yes, over MCP, and proposes changes | No: it reads the vault, it doesn't keep it |
| **Antigravity CLI** | Yes, with `scoutctl query` | Not yet. The adapter is in releases, but every run is refused until a run's own copy of agy can sign in ([#911](https://github.com/Raven-Scout/Scout/pull/911), draft). It will start with research runs only. |
| **Codex CLI, Gemini CLI** | Yes, with `scoutctl query` | Not yet. Both can be set up as previews, but Scout refuses every run until its safety checks are proven to hold in them. |
| **Any other agent that runs a command** | Yes, with `scoutctl query` | No |

`scoutctl query` gives any of them the same read verbs as Duet, as versioned JSON, through the same privacy views. The
evidence behind each row is in [`docs/runtimes.md`](runtimes.md).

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

## See what it finds before you install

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
send, without sending or writing anything, or `--local-only` to send nothing. [The privacy policy](../PRIVACY.md) lists
everything it reads.

The [terminal install](../README.md#without-the-app-or-on-linux) finishes the folder `try` wrote instead of starting over. On a
first install, with no installer options, it also runs `try` for you and asks before it sends anything to Claude.
