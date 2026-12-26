- **`scoutctl kb` as a delegate or another person's agent needs `SCOUT_DATA_DIR`.** A session with
  `SCOUT_MODE` set, or `SCOUT_READER` set to anything but `owner`, now reads only the vault `SCOUT_DATA_DIR`
  names: `--repo` and the working folder no longer choose it, and with `SCOUT_DATA_DIR` unset every `kb`
  command is refused (exit 3). Scout's runners and `scoutctl delegate init` already export it. A script of
  your own that sets only `SCOUT_READER` must set `SCOUT_DATA_DIR` to the vault (or the mirror clone)
  too. The doctor's advice for a run script that doesn't mark its reads as unattended now names it.
