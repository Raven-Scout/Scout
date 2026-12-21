- A scheduled run can't change the folders Claude Code loads plugins from. Plugins kept outside Claude Code's own plugin folder, such as a marketplace added from a folder on your Mac, are now protected in both layers (the hooks and the sandbox), like that folder already was. Runs still read them, and updating them yourself works as before.
- A scheduled run no longer writes a `.claude` folder anywhere in the vault, not only the one at its top.
- The run's hooks and its sandbox share one list of what Claude Code reads beside its settings in `~/.claude` (skills,
  agents, commands, `CLAUDE.md` and the rest): a scheduled run writes none of it.
