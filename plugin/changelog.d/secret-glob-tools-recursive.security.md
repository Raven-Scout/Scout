- **A scheduled run's Grep or Glob that can reach Scout's secrets is denied by what its filter matches, not how it's
  spelled** (`engine/scout/hooks/kb_read_gate.py`, `engine/scout/kb/hook_paths.py`). The Grep and Glob tools' filter
  was judged by whether it spelled `scout-secrets`, so `Glob ~/.scout-secr*/**`, `Glob **/token` from `~`, and a
  Grep from `~` with no filter or with `*.py` passed. The search's path joined with each glob in its filter (braces
  expanded; a name with no folder taken at any depth, one with a folder anchored at the path) is now matched against
  every secrets path in the shell's terms, dot folders included; a Grep with no filter, or only exclusions, is
  denied when its path holds a secrets folder.
- **A scheduled run's recursive read of a folder that holds Scout's secrets is denied**
  (`engine/scout/kb/live_run.py`, `engine/scout/kb/raw_read.py`). `grep -r x ~`, `rg x ~`, `cd ~ && rg x`,
  `find ~ -type f -exec cat {} +`, `find ~ | xargs cat`, `tar -czf out.tgz ~` and their kin read the secrets
  without naming them. A reader that takes in what the files below a folder hold (`grep -r`, `ugrep`, `rg`, `ag`,
  `ack`, `diff -r`, `find -exec`, `fd -x`; with no path, the folder it runs in), an archiver's input, an `xargs`
  reader's listed roots and an unknown program's operands are now a secret read when they hold a secrets folder
  (`~`, `/`, a parent of `$SCOUT_SECRETS_DIR`), globs judged as patterns. Searches inside the vault or a repository
  hold none and pass, as does listing names (`ls`, `find` without `-exec`, `tree`, `du`, `rg --files`). An
  exclusion like `--exclude-dir=.scout-secrets` isn't honoured: a link or another letter case gets past it. The
  deny now says to search a narrower folder.
