- A scheduled run can't change the folders Claude Code loads plugins from. Plugins kept outside Claude Code's own plugin folder, such as a marketplace added from a folder on your Mac, are now protected in both layers (the hooks and the sandbox), like that folder already was. Runs still read them, and updating them yourself works as before.
- The `.claude` folders of projects kept in the vault now get the same protection as the vault's own.
- The run's hooks and its sandbox share one list of what Claude Code reads beside its settings in `~/.claude` (skills,
  agents, commands, `CLAUDE.md` and the rest): a scheduled run writes none of it.
- `scoutctl bootstrap doctor` says when a link in a plugin or in `~/.claude/skills` leads to a folder scheduled runs or
  other programs write in. If the link is meant, mark the warning reviewed.
