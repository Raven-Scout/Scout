# Raven Scout

One short list of what needs you today, from the tools you already connected to Claude.

Ask for your list, and Claude reads your recent messages, mail, calendar, tickets, pull requests and meeting notes. It
checks them against each other and gives you at most seven items, each with a link to where it came from. When two
sources disagree, it shows you both instead of picking one.

If you want that list every morning without asking, the plugin also explains how to set up
[Scout](https://github.com/Raven-Scout/Scout), a free and open-source app that makes it on your own computer.

## Try it

After you install the plugin, ask Claude:

1. "Use Raven Scout to show me what needs me today."
2. "Raven Scout: make today's list from my calendar and email only."
3. "How do I set up Scout so I get this list every morning?"

You need at least one connector, such as Slack, Gmail or Google Calendar, turned on in Claude's settings. The more of them
you have, the more Claude can check against each other.

## What it contains

| Skill | What it does |
|---|---|
| `today` | Reads your connected tools and answers with the list, in the chat |
| `setup` | Explains how to install Scout yourself. It installs nothing |

## What it reads, runs and sends

- **Reads:** the connectors you turned on, with the access you gave them, and only when you ask.
- **Writes:** nothing. The `today` skill tells Claude not to send, change or delete anything, and to save no files.
- **Runs:** nothing. The plugin is text instructions. It has no scripts, hooks, servers or packages.
- **Sends:** nothing to us. What Claude reads is handled by Claude under your own account, as in any conversation.

Scout, the separate app, does more: it starts Claude Code sessions on a schedule and keeps notes in a folder on your
computer. The [privacy policy](https://raven-scout.github.io/Scout/privacy.html) covers Scout's plugins and apps.

## If something goes wrong

- **"No tools to read":** turn on a connector in Claude's settings, then ask again in a new conversation.
- **A tool is missing from the list:** the last line of the answer names any tool Claude couldn't read. Sign in to that
  connector again.
- **An item is wrong or already done:** open its link to check, and tell Claude. The list is a summary, and it can be wrong.

Questions and bugs: [GitHub issues](https://github.com/Raven-Scout/Scout/issues).
Security problems: [security policy](https://github.com/Raven-Scout/.github/blob/main/SECURITY.md).

[MIT license](https://github.com/Raven-Scout/Scout/blob/stable/LICENSE). Scout is an independent project and isn't affiliated with Anthropic.
