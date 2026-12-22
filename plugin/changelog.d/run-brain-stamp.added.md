- **Each run's ledger row says which brain it was given** (#930): the SHA-256 and size of its brain file
  (`SKILL.md`, `DREAMING.md`, `RESEARCH.md` or `RESPOND.md`), taken just before the session starts, and the
  plugin version (`brain_sha256`, `brain_bytes`, `plugin_version` in `run-outcomes.jsonl` and
  `scoutctl runs --json`). A change in a run's cost or behaviour can now be set against a change in its
  instructions. A run that starts no session, or one from before this version, has none of them.
