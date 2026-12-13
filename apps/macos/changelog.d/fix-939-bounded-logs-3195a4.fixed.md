- **Run costs stay on the history list when the engine trims its usage log.** The engine now moves
  `usage-tracker.jsonl` to `usage-tracker.1.jsonl` when it reaches its size cap (#939), and the app reads
  that older copy before the live file, so the costs of earlier runs don't vanish right after a move.
