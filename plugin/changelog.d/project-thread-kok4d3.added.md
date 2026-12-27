- `scoutctl kb forget "<name>"` lists every place that names a person: notes, tasks, logs, the vault's history, git
  remotes, agents' copies and what is shared through Agnes. It writes nothing.
- With `--remove` it shows each change and asks first. Then it deletes their note, takes their name out of the other
  files and says what remains. Earlier versions in the history keep the name, and so do backups. A first name alone is
  listed, not removed, until you add it with `--also`. Scheduled runs can use neither.
