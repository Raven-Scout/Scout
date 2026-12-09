- **A vault whose git store stopped being packed can be put right** (`engine/scout/vault_maintenance.py`, #923).
  After each commit git starts its own maintenance, which takes `objects/maintenance.lock` and, if that file is
  already there, exits without a word. The lock is an empty file, so a git process killed while holding it switches
  the repository's packing off for good: on one long-running vault the store grew to tens of thousands of loose
  objects with no `gc` setting anywhere. `scoutctl vault maintenance` removes a maintenance lock and `tmp_obj_*`
  files more than a day old, runs `git worktree prune` (only records whose folder is gone) and runs `git gc --auto`
  in the foreground, never `--prune=now` or `--aggressive`. It prints before and after counts, has `--dry-run` and
  `--json`, and refuses while a run holds the vault's lock. It works only on the vault's own repository, never
  one that merely contains the vault's folder, and its output names no path outside the vault. Nothing runs it on
  a schedule yet.
