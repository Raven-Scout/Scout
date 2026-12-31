---
name: setup
description: Use when the user asks how to install or set up Scout (Raven Scout), the open-source app that keeps notes about their work on their own computer, or asks how to have Raven Scout notes kept up to date without asking each time. Explains the steps. It installs nothing itself.
---

# Set up Scout

Tell the user how to set Scout up. Don't install it for them: don't download anything and don't run an installer. They do each step.

## What to say first

Say this in your own words, before any step:

- Scout is a separate, free and open-source program (MIT license). It isn't part of this plugin and isn't made by Anthropic.
- It starts Claude Code sessions on the user's own computer at set times, about eight on a weekday. They read the tools the user picks, keep linked notes about people, projects and decisions in a folder on that computer, and write a short daily list.
- It needs a paid Claude plan, and each session counts against that plan's usage.
- There is no Scout account and no Scout server.

## The steps

**On a Mac** (macOS 15.7 or later):

1. Open https://raven-scout.github.io/Scout/ and download Scout.
2. Open the app. It goes through the setup one screen at a time.

The step-by-step guide, for people who don't write code, is https://github.com/Raven-Scout/Scout/blob/stable/docs/getting-started.md

**On Linux:** Scout runs from the terminal, without the app. The steps are under "Without the app, or on Linux" at https://github.com/Raven-Scout/Scout#without-the-app-or-on-linux

**On Windows:** Scout doesn't run there. The `note` skill in this plugin still works.

## If they ask to look first

- What Scout reads, writes and contacts: https://github.com/Raven-Scout/Scout/blob/stable/PRIVACY.md
- The source code: https://github.com/Raven-Scout/Scout
- Questions and problems: https://github.com/Raven-Scout/Scout/issues

Don't promise results, and don't compare Scout with other products. If you don't know something about Scout, point to the pages above.
