- **A run cut off by a restart or a power cut is no longer lost** (`engine/scout/lost_runs.py`,
  `engine/scout/scripts/schedule_tick.py`, `templates/scripts/claude-with-retry.sh.tmpl`). Such a run left no record, so
  Health showed a gap and the schedule waited for its next slot. The scheduler now records it as `interrupted`. If the
  run had made no commits, it is offered again, within the same limit of two retries as other runs. If it had made
  commits, it continues from them once, on what is left of its budget, and never starts over. This needs the run still
  to be inside its missed window. A run you stopped yourself is left stopped. Run `/scout-update` to get the new runner
  scripts: until then a run that had made commits is recorded but not continued.
