# Raven Scout

Notes about your work that say where each fact came from, written from the tools you already connected to Claude.

Name a person, a project or a decision, and Claude reads your messages, mail, calendar, tickets, pull requests, documents
and meeting notes about it. You get one page, in the chat. Each fact links to its source, and a secondhand fact that
only one source gives is marked. When two sources disagree, the note shows both and asks you, instead of picking one.

If you want notes like these kept up to date without asking, the plugin also explains how to set up
[Scout](https://github.com/Raven-Scout/Scout), a free and open-source app that keeps them as plain files on your own
computer.

## Try it

After you install the plugin, ask Claude:

1. "Use Raven Scout to write a note about the website launch."
2. "Raven Scout: what do we know about the pricing decision, and where do my tools disagree?"
3. "How do I set up Scout so it keeps these notes for me?"

You need at least one connector, such as Slack, Gmail or Google Calendar, turned on in Claude's settings. The more of them
you have, the more Claude can check against each other.

## What it contains

| Skill | What it does |
|---|---|
| `note` | Reads your connected tools and answers with a sourced note, in the chat |
| `setup` | Explains how to install Scout yourself. It installs nothing |

## What it reads, runs and sends

- **Reads:** the connectors you turned on, with the access you gave them, and only when you ask.
- **Writes:** nothing. The `note` skill tells Claude not to send, change or delete anything, and to save no files. You decide where to keep the note.
- **Runs:** nothing. The plugin is text instructions. It has no scripts, hooks, servers or packages.
- **Sends:** nothing to us. What Claude reads is handled by Claude under your own account, as in any conversation.

Scout, the separate app, does more: it starts Claude Code sessions on a schedule and keeps notes in a folder on your
computer. The [privacy policy](https://raven-scout.github.io/Scout/privacy.html) covers Scout's plugins and apps.

## If something goes wrong

- **"No tools to read":** turn on a connector in Claude's settings, then ask again in a new conversation.
- **A tool is missing from the note:** the end of the answer names any tool Claude couldn't read. Sign in to that
  connector again.
- **A fact is wrong or out of date:** open its link to check, and tell Claude. The note is a summary, and it can be wrong.

Questions and bugs: [GitHub issues](https://github.com/Raven-Scout/Scout/issues).
Security problems: [security policy](https://github.com/Raven-Scout/.github/blob/main/SECURITY.md).

[MIT license](https://github.com/Raven-Scout/Scout/blob/stable/LICENSE). Scout is an independent project and isn't affiliated with Anthropic.
