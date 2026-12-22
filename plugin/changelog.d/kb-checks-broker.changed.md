- In a scheduled run with a run broker, `scoutctl kb lint` and `kb check-fact-check` go through the broker like the other
  `kb` commands. There, `kb lint`'s lossless check compares with `HEAD` only, and `kb check-fact-check` uses the vault's
  own pre-fetched context.
- The hooks that label a note, and the read gate's check for an agent's note you haven't accepted, ask the run's broker
  when the run's sandbox refuses them the note, and treat it as private or not accepted when nobody can say.
- `scoutctl kb lint --lossless-path` says so when the old revision has no such text file, instead of ending in an
  internal error.
- Scout reads notes from regular files only: anything else with a note's name counts as unreadable, so private.
