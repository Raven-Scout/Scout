- **Groundwork for a daily briefing that runs on Agnes instead of your computer** (`engine/scout/hosted/assemble.py`,
  `phases/agnes/`). The engine can build that run's instructions from the same rules as `SKILL.md`, so a rule changed
  for one changes for both. The run reads Google Calendar, Gmail, GitHub, Linear and Slack, whichever you have on, and
  adds your own rules from `phases.local/SKILL/`; other connectors, custom ones included, are left out and named in a
  warning. No command uses it yet, and your own runs' files are the same as before.
- A section in `phases/` can say where it runs with `runs_in: [laptop, agnes]`; without it, a section is for your
  computer only. A misspelled key or an unknown place is an error.
