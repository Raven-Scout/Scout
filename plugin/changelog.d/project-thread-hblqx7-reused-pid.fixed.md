- **A killed run's leftover lock no longer blocks later runs when another program got its process number.** The
  system reuses process numbers, so the lock could look held for days and every run was skipped. Scout now takes the
  lock over when the process with that number started more than five minutes after the lock was written and isn't a
  Scout run, `scoutctl` or Python. It never signals that process.
