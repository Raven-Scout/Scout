- Each run now records which sections of its instructions it read (#930). `scoutctl brain-reads summary` shows, by
  mode, the sections recent runs opened or skipped, and says what it can't see. `scoutctl runs --json` has a new
  `brain_reads` key with each run's totals. Only counts and the names of sections Scout ships are kept, never the
  file's text. The step runs after the session has ended and can't change the run.
