- **Health turns red when a git merge or cherry-pick in the vault was left unfinished for an hour**
  (`vault.merge_unfinished`). Git then refuses every run's commit, and nothing said why. Scout only reports it:
  finishing it means choosing which text to keep, and undoing it could drop what runs wrote since.
