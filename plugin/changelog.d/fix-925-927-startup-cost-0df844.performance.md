- **`scoutctl hook connector-log` no longer loads the whole CLI** (`engine/bin/scoutctl`,
  `engine/scout/hooks/__main__.py`, #927). The plugin has not wired this hook since the Stop hook took
  over the per-call log, but a vault whose own `.claude/settings.json` still lists it as a PostToolUse
  hook runs it after every tool call of a scheduled run. The launcher now sends it to the thin hook
  entry, as it does the gates: one call took about 470 ms before and about 205 ms after on a loaded
  machine. What it logs, prints and returns is unchanged, and the typer command still works when
  called directly.
- **The config is parsed once per process, not on every read** (`engine/scout/config.py`, #925).
  `load_config` parsed the packaged defaults and the vault's `scout-config.yaml` on every call, 20 to
  30 ms each time, and one `scoutctl bootstrap doctor` run parsed those two files 18 times on a bare
  vault. Each file's parse is now kept while its modified time, change time, size and inode stay the
  same, and every caller gets its own copy. A file written in the last two seconds is never cached,
  so an edit is always seen. A repeat `load_config` takes about 0.4 ms. The YAML loader itself is
  unchanged: libyaml's faster loader reads some files differently, and privacy labels depend on the
  pure one (`engine/scout/yaml_safe.py` says which).
