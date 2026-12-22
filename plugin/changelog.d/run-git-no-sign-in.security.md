- **A scheduled run's git no longer uses the owner's sign-in.** No phase needs git over the network, so each run starts
  with git's credential helpers cleared, no password prompt, no ssh and no usable push address, and on macOS the run's
  sandbox doesn't start git's credential helpers. `scoutctl engine clone` and `scoutctl engine push` work as before: the
  run brokers do them from outside the run, with your sign-in.
