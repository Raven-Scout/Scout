<div align="center">

<img src="docs/assets/scout-icon.svg" alt="Scout app icon" width="96" height="96">

# Scout

**Your work, kept in notes you own.**

Scout reads your Slack, email, calendar and tickets, and keeps linked notes about your people, projects and
decisions, as plain files on your computer. Each morning it also leaves you a short list of what needs you. It's free
and open source.

[**Download for Mac**](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg) ·
[Set it up](#set-it-up) ·
[Step-by-step guide, no coding needed](docs/getting-started.md) ·
[Website](https://raven-scout.github.io/Scout/)

<img src="docs/assets/scout-morning.svg" alt="Nine messages came in from Slack, Linear, Calendar, Gmail and GitHub. Scout leaves three items: send the gateway capacity numbers, decide the catalog quota, where the ticket says 500 and Sam says 1,000, and send the vendor survey answers." width="820">

<sub>A sample morning with invented names. In the Mac app, a note under each item says why it's there.</sub>

[![Latest release](https://img.shields.io/github/v/release/Raven-Scout/Scout?label=release&color=2f6f4f)](https://github.com/Raven-Scout/Scout/releases/latest)
[![plugin-test](https://github.com/Raven-Scout/Scout/actions/workflows/plugin-test.yml/badge.svg?branch=main)](https://github.com/Raven-Scout/Scout/actions/workflows/plugin-test.yml)
[![Platform](https://img.shields.io/badge/app-macOS%2015.7%2B-555?logo=apple)](#set-it-up)
[![License: MIT](https://img.shields.io/github/license/Raven-Scout/Scout?color=blue)](LICENSE)

</div>

## What it does for you

- **One short list instead of five inboxes.** Scout reads the tools you choose, puts the pieces together, and writes
  down what needs you. A few more runs through the day keep the list current.
- **It asks when your tools disagree.** If a ticket says 500 and a colleague says 1,000, Scout records both, says where
  each came from, and asks you.
- **It remembers, in files you own.** People, projects and decisions become plain Markdown notes in a folder on your
  computer, with their sources. Ask them a question with `/scout-ask` in Claude Code, or open them in any editor.
- **You can correct it and undo it.** Comment on an item or reply 👎 in Slack, and an evening run reads it. Changes to
  your notes are saved in git, so you can take them back. A message already sent can't be unsent.

## See a real run

<img src="docs/assets/scout-replay.svg" alt="Replay of a real Scout run: it reads GitHub, Linear, Slack, Calendar and Gmail, writes four cited facts into a project's notes, sends a 200,000 versus 100,000 row-cap conflict to the review queue as contradicted, updates the action items and commits" width="820">

<sub>A real run, sped up: Claude Code on a demo vault of invented names and data, with its connectors stubbed
(<a href="docs/demo/record-replay.sh">how it was recorded</a>).</sub>

## Set it up

You need a Mac with macOS 15.7 or later and a **paid Claude plan**. Max is recommended, because each run counts against
your plan's usage and there are several on a weekday. There's no separate API key.

1. **Connect your tools to Claude** at [claude.ai/settings/connectors](https://claude.ai/settings/connectors). Any of
   them will do.
2. **[Download Scout](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg)**, drag it into Applications and open it.
3. **Follow the setup screens.** They help you install Claude Code and sign in, then ask for your details, your
   spending limits and which tools Scout may read.
4. **Choose "Run your first briefing now".** The list appears in the app under **Action Items**. The
   first one can be short, and later lists build on the notes Scout keeps.

After that, Scout runs by itself. The morning list starts at 8:00 on weekdays and 8:30 at weekends, and you can move it.
If you've never used Terminal, the [step-by-step guide](docs/getting-started.md) takes you through each screen.

**Works with** Slack, Gmail, Google Calendar, Google Drive, Linear, GitHub (through its [`gh`](https://cli.github.com)
command), Granola and Fathom. Scout can [draft a connection](docs/going-further.md#works-with) for other tools you've
connected to Claude Code, for you to check.

**Not for you yet** if you're on Windows or a free Claude plan, or want something that answers people for you.

### Without the app, or on Linux

This is the only way on Linux.

1. Install [Claude Code](https://docs.claude.com/claude-code).
2. Sign in. Don't skip this: Scout's runs fail without it.

   ```bash
   claude auth login
   ```

3. Install Scout. This asks its questions in the terminal, creates `~/Scout` and schedules the runs:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
   ```

You don't need Homebrew or Python. A Mac without Apple's Command Line Tools is asked to install them first. On Linux you
need `git`, and cron has to be running, or no scheduled run ever starts: `pgrep -x 'cron|crond'` prints a number when it
is. If your shell then can't find `scoutctl`, add `~/.local/bin` to
your `PATH`. To check that everything is healthy, type `/scout-status` in Claude Code.

Both ways install the latest release, never unreleased work on `main`. You can [read `install.sh`](install.sh) first.
If you set Scout up from the terminal, Scout.app adopts that install as it is.

Want a taste before you connect anything? `scoutctl try` [looks through what's already on your
Mac](docs/going-further.md#see-what-it-finds-before-you-install) and writes a short first briefing.

## Your notes stay yours

| | |
|---|---|
| **Where it all lives** | In a folder on your computer, `~/Scout` by default. If you stop using Scout, you keep it. |
| **What leaves your computer** | Scout sends what it reads to Claude, under your own Claude account. There's no Scout account and no Scout server. |
| **What it does in your tools** | Its scheduled runs mostly read. They can send you a summary, and change a Linear ticket when you ask. |
| **What it costs** | Scout is free. Its runs use your Claude plan, and you set how much they may use, by Scout's own estimates. |

[PRIVACY.md](PRIVACY.md) has the details, including what the Mac app downloads from GitHub.

## More you can do

- **[Let your other AI agents read the notes](docs/going-further.md#one-vault-across-your-agents-and-devices).** Any
  agent that can run a command can search them, and [Claude Duet](docs/going-further.md#claude-duet-your-vault-on-your-phone)
  can read them from your phone through a server you run. Each agent sees only what you allow.
- **[Give it a question to research for weeks](docs/going-further.md#the-lab-research-you-steer).** Scout proposes
  research threads, works only the ones you approve, and starts with your comments.
- **[Work through the list with Claude](docs/going-further.md#commands).** `/scout-work` takes today's items one at a
  time and acts only when you say yes.
- **[See how Scout changes itself](docs/going-further.md#the-changes-tab-every-change-it-makes-to-itself).** It edits its
  own instructions as it learns from its mistakes. The app shows each change, the reason, and an undo.

## FAQ

<details>
<summary><b>Why not just use Claude's own morning brief?</b></summary>

If a morning brief is all you want, use Claude's. Claude Duet is included with Pro, Max, Ultra and Team plans in many
countries, though not yet in the EEA, UK or Switzerland. It keeps working while your computer is off, and it can draft
your replies.

Scout is for keeping the notes behind the brief. It writes linked pages about your people, projects and decisions, as
plain files on your computer. The notes say where facts came from, and when your tools disagree, Scout keeps both
versions and asks you. You can undo what it writes, and choose what each of your other AI agents may read.

The trade-offs: Scout adds several Claude runs a day to your plan's usage, and it can't run while your computer is
asleep. You can use both. Duet can read Scout's notes, but connecting them takes some technical setup.
</details>

<details>
<summary><b>What does it cost?</b></summary>

Scout is free and MIT licensed. Its runs use your Claude plan's usage, like any other Claude Code session. Two limits
keep that in check (`scoutctl budget show`): one on what Scout spends in any five hours, worked out from the daily budget
you set, and one on each run. They're Scout's own estimates, so a day can still come out above or below that budget. You
can move any run to a cheaper model.
</details>

<details>
<summary><b>Does my data go to you?</b></summary>

No. There is no Scout account or server, and the app and engine send no analytics. To do its work, Scout sends content from your tools to Claude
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
Linux, scheduled runs aren't sandboxed by default, and Lab experiments don't run. There's no Windows support.
</details>

<details>
<summary><b>Scout has gone quiet. What now?</b></summary>

Almost always your Claude Code sign-in has expired. In the app, open **Settings ▸ Engine** and choose **Sign in to Claude
again**. Without the app, run `claude auth login`. The next run picks it up. There is also a sign-in that lasts a year,
`scoutctl auth setup-token`, but runs that use it can't read the tools you connected at claude.ai, such as Slack, Gmail
and Calendar, so most people shouldn't. For anything else, start with `scoutctl bootstrap doctor`. More in the plugin's [troubleshooting FAQ](plugin/README.md#faq--troubleshooting).
</details>

<details>
<summary><b>Do I need Obsidian?</b></summary>

No. The knowledge base is plain Markdown with `[[wikilinks]]`. Obsidian gives you a graph view, but any editor works.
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
| [Getting started](docs/getting-started.md) | Setup and daily use, one screen at a time, for people who don't code. |
| [Going further](docs/going-further.md) | The schedule, other agents, research, how it works, supported tools and commands. |
| [`plugin/README.md`](plugin/README.md) | The full reference: install options, session types, connectors, knowledge graph, budget, customization, troubleshooting. |
| [`apps/macos/README.md`](apps/macos/README.md) | The Mac app: features, settings, updates, building from source. |
| [`docs/architecture/`](docs/architecture/README.md) | C4 diagrams of the plugin and engine. |
| [`plugin/CHANGELOG.md`](plugin/CHANGELOG.md) · [`apps/macos/CHANGELOG.md`](apps/macos/CHANGELOG.md) | What changed in each release. |
| [`docs/superpowers/specs/`](docs/superpowers/specs) | Design specs behind the larger features. |
| [PRIVACY.md](PRIVACY.md) · [TERMS.md](TERMS.md) | What Scout does with your data, and the terms of use. |

## For AI agents and contributors

Start with [CONTRIBUTING.md](CONTRIBUTING.md): which folder owns what, which tests to run, changelog fragments, the rules
that break things when ignored, and how a release is cut. This repo ships two artifacts from one version, the plugin with
its engine ([`plugin/`](plugin)) and the Mac app ([`apps/macos/`](apps/macos)). **Work in the subtree that owns the change,
and read its `CLAUDE.md` first**; the root [`CLAUDE.md`](CLAUDE.md) holds the rules that span both.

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
