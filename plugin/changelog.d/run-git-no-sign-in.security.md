- **In a scheduled run, git's configured credential helpers, password prompts and ssh are off, and its ordinary push
  addresses don't work.** No phase needs git over the network. On macOS the run's sandbox also refuses separate helper
  programs named `git-credential-*`, such as the keychain one. `scoutctl engine clone` and `scoutctl engine push` work as
  before: the run brokers do them from outside the run, with your sign-in.
