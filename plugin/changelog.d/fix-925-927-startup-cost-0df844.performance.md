- **`scoutctl hook connector-log` no longer loads the whole CLI** (`engine/bin/scoutctl`,
  `engine/scout/hooks/__main__.py`, #927). The plugin has not wired this hook since the Stop hook took
  over the per-call log, but a vault whose own `.claude/settings.json` still lists it as a PostToolUse
  hook runs it after every tool call of a scheduled run. The launcher now sends it to the thin hook
  entry, as it does the gates: one call took about 470 ms before and about 205 ms after on a loaded
  machine. What it logs, prints and returns is unchanged, and the typer command still works when
  called directly.
