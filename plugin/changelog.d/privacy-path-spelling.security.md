- **A privacy rule that keeps a file in now matches its path in any letter case and Unicode form**
  (`engine/scout/kb/{privacy,lint_config,lint_privacy,file_walk,structure}.py`, `engine/scout/repo_sync.py`,
  `engine/scout/delegate_mirror.py`). This covers `local_only`, private `visibility_defaults`,
  `visibility_forced_private`, `shared_files`, the phone inbox, a delegate's `never` list, and the entries of
  `federation_ceilings` and `federation_defaults` that narrow a share. So `knowledge-base/Personal/` is private as
  `knowledge-base/personal/` is, and `café` is one name whether its accent is one character or two. A rule that lets
  a file out (`sync_allow`, a `normal` default, a ceiling, a folder's scope) matches only the spelling it names. The
  commit check, the sync, a delegate's mirror and the policy sent to Agnes follow the same rule. The sync keeps home
  every file the label calls local-only.
- The classifier version goes to 10, so cached labels rebuild, and `privacy-corpus.json` gains cases for it. The
  Agnes indexer needs the new corpus and the same matching.
