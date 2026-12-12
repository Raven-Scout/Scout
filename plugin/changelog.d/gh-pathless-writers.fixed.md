- **A scheduled run's hook now refuses gh's other writers that name no path, with a message that says what
  still works** (`engine/scout/kb/live_run.py`, `engine/scout/hooks/kb_read_gate.py`, `hooks/prefilter.sh`).
  `gh skill install|add` (`gh skills …` too), `gh skill update` and `gh skill publish` (but for a `--dry-run`;
  `publish --fix` rewrites skills) write an agent's skills folder in the vault (`.agents/skills`, `.claude/skills`…)
  or in the home folder; `gh repo set-default` (and `--unset`) writes the repository's `.git/config`; and
  `gh copilot` runs the Copilot CLI, another agent, downloading it into gh's data folder first if it isn't
  installed (`--remove` deletes that copy). The write gate and the run sandbox refused what they write; the hook now
  refuses the command itself, judged as #910 judges gh's settings writers (by name, path and letter case, behind
  wrappers, shells and chains, with a subcommand the shell fills in or expands counted as a write, and a
  `--dry-run`/`--view` that a later `=false` or a word the gate can't read may undo counted as off). gh's reads still
  pass: `gh skill list|ls`, `search`, `preview|show`, `update`/`publish --dry-run`, `gh repo set-default --view`,
  `gh repo view|list`, `--help` on any of them, and `gh copilot --help` and `gh help copilot`. An option's value
  written as the next word is no flag (`gh skill publish --tag --dry-run` publishes). A word before gh's command
  word that may make `copilot` (spelling it, a brace list or zsh group that does, or a glob that may match the name, a zsh
  qualifier or `**/` included) is now
  refused too, since copilot runs with whatever words follow it.
