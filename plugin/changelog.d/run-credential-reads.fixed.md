- **A scheduled run can't read the owner's credential files any more** (`engine/scout/sandbox/profile.py`,
  `engine/scout/kb/hook_paths.py`, `engine/scout/hooks/kb_read_gate.py`, `engine/scout/kb/live_run.py`,
  `hooks/prefilter.sh`). Runs have network access, and the OS sandbox only denied writes to `~/.ssh`, so a run could
  read a private key, `~/.aws`, `~/.gnupg`, `~/.netrc` or `~/.docker/config.json` and send it out. The kernel profile
  now denies reading them (`~/.ssh`'s `config`, `known_hosts*` and `*.pub` excepted, so ssh still works), and the KB
  read gate refuses a Bash read, an inline program, a network sender's file (`curl -d @file`, `gh gist create`), a
  Read, a Grep or a Glob that names one, with a plain message. A run needs none of them: the run broker pushes and
  clones outside the sandbox. `~/.config/gh` stays readable for `gh`.
