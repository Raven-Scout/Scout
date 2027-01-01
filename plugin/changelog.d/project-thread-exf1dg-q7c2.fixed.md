- **A task that vanishes on a day another is added now fails `check-continuity`.** It compared totals, so a new task
  hid a lost one, and a carried task could be given a new tag. It now accounts for every id, and says how to: put the
  row back with its tag, or close it with its evidence. In its JSON, `missing` no longer lists closed or archived ids.
