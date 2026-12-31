- **`scoutctl query --repo` for a pinned agent names the configured vault only.** With `SCOUT_READER` (not `owner`) or
  `SCOUT_MODE` set, a `--repo` that isn't the vault in `SCOUT_DATA_DIR`, or the installed one when that is unset, is
  refused (exit 3). To point such an agent at another vault, set `SCOUT_DATA_DIR` to it.
