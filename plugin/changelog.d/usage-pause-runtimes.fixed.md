- A usage limit now pauses only the runs on the agent runtime that hit it, and until it lifts. A run on another
  runtime, such as a model on this machine, no longer ends a Claude pause early in run health, uses up a held schedule's
  second chances before the limit lifts, or is itself refused by "Run now" because of Claude's limit. Run health names
  the runtime a limit belongs to.
