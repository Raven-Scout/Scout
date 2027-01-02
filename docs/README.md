# Scout — docs (app and plugin)

Design docs and implementation plans for features in this repo. Filed by topic, one design + one plan per feature.

## Current docs

| Topic | What it covers |
| --- | --- |
| [Getting started](getting-started.md) | One-page setup and daily-use guide for people who don't code. |
| [Windows, through WSL 2](windows-wsl.md) | Setting Scout up in Windows' own Linux. Not used day to day yet. |
| [Extending Scout](extending.md) | How to add a connector, a skill or an instruction. |
| [Back up or move Scout](moving-computers.md) | Back your Scout folder up to one file, and restore it on a new computer. |
| [Architecture](architecture/README.md) | System context, components, deployment, and scheduled runs. |
| [MCP server](mcp-server.md) | Server setup and tools. |
| [Importing notes](importing-notes.md) | Bring an Obsidian vault or a folder of Markdown notes into Scout. |
| [Query CLI](query-cli.md) | Command-line queries against the knowledge base. |
| [Runtimes](runtimes.md) | Runtime choices and how Scout launches work. |
| [For open source maintainers](open-source-maintainers.md) | What waits on you in your GitHub projects, with only a GitHub sign-in. |
| [Environment reference](reference/environment.md) | Configuration and environment variables. |
| [Design and implementation history](superpowers/README.md) | Design notes, plans, and follow-ups. |
| [Website](index.html) | Landing page, [styles](site.css), [scripts](site.js), [privacy policy](privacy.html) and [terms](terms.html). |
| [Historical schedules design](schedules-design.md) | Original design for scheduling. |
| [Historical schedules plan](schedules-plan.md) | Original implementation plan for scheduling. |

## Where things go

- **Design docs** live here as `<topic>-design.md`. Each captures the spec after brainstorming: what we're building, what we're not, what the architecture looks like, and how to verify. Design docs get committed *before* implementation.
- **Implementation plans** live here as `<topic>-plan.md`. Each breaks a design into bite-sized TDD tasks with failing tests, real code, and commits. They're most useful during execution but stay around as a narrative record of how a feature was built.
- **The [macOS backlog](../apps/macos/BACKLOG.md)** is the running list of things to tackle next. Shipped items move to its "Shipped" section with the date.

## Writing a new one

If you're using the [superpowers](https://github.com/anthropic-experimental/superpowers) plugin, the `brainstorming` and `writing-plans` skills produce these files naturally. Otherwise, mimic the linked design and plan for structure — prose-first, YAGNI-aware, explicit about non-goals and test strategy.
