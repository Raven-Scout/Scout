- **A scheduled run's globbed read of Scout's secrets is denied even when the disk doesn't match it**
  (`engine/scout/kb/hook_paths.py`, `engine/scout/hooks/kb_read_gate.py`). The run gate judged a Bash read of a
  secret by its literal spelling and by the glob's matches on disk, so `cat ~/.scout-secr*/new-key` passed while
  the file wasn't there yet, and `cat ~/.scout-secr[^x]ts/key` passed because Python's glob reads `[^x]` as `^` or
  `x` where the shell reads "not x" (security re-check of #831, round 2). A glob is now also matched as a pattern
  against every secrets path, in the shell's terms: brackets with `^` or `!` and POSIX classes, letter case
  ignored, `**` across folders, and extendedglob syntax the gate doesn't model taken as any name. A wildcard
  matches a leading `.` only when the command turns on zsh's GLOB_DOTS, bash's dotglob or GLOBIGNORE, or uses a
  `(D)` qualifier. The OS sandbox already denied these reads; this closes them in the hook layer too, for runs
  with the sandbox off or in conflict mode.
- **Tests for extracting into protected folders** (`engine/tests/unit/test_secret_glob_and_extract_gate.py`):
  `tar -x -C` and `ditto` into Claude Code's settings folder, a repository's `.git/hooks`, the owner state folder
  and each owner store, or a folder holding one, are denied by the copy and extract judging.
