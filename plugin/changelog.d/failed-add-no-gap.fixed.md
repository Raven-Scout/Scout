- **A save that git blocked no longer makes a run's record of its commits incomplete.** When another program held
  git's lock for a moment, nothing was committed, but Scout counted the attempt as an unknown commit. It then guessed
  from the time of day, and your own commits could be listed as the run's.
