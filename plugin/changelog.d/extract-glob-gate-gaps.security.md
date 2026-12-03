- **A scheduled run's globbed read of Scout's secrets is denied even when the disk doesn't match it**
  (`engine/scout/kb/hook_paths.py`, `engine/scout/hooks/kb_read_gate.py`, `engine/scout/kb/live_run.py`). The run
  gate judged a Bash read of a secret by its literal spelling and by the glob's matches on disk, so
  `cat ~/.scout-secr*/new-key` passed while the file wasn't there yet, and `cat ~/.scout-secr[^x]ts/key` passed
  because Python's glob reads `[^x]` as `^` or `x` where the shell reads "not x" (security re-check of #831,
  round 2). A glob is now also matched as a pattern against every secrets path, in the shell's terms: brackets with
  `^` or `!` and POSIX classes, letter case ignored, and `**` across folders. The match never backtracks and has a
  time limit past which it counts as a secret read, since a hook that times out allows the call. Brace lists and
  zsh groups are expanded before the check (`~/.scout-{secrets,x}/key`), and the disk check reads brackets as the
  shell does, so a link to the secrets folder is found by `~/lin[^x]/key` too.
- **A command that may change the shell's glob options is read fail-closed.** Such a command lets a wildcard match
  a leading `.` and makes extendedglob's `^`, `~`, `#` and `<…>`, ksh's `@(…)`, `!(…)`, `+(…)`, `*(…)` and `?(…)`,
  and an unexpanded brace list match any name. It counts when:
  - `setopt`, `unsetopt`, `shopt` or `set` names an option other than the few that leave dot matching and pattern
    syntax alone (`nullglob`, `nomatch`, `errexit`, `pipefail`…), or passes an argument that isn't a literal flag or
    name (`set $x`, `set "$@"`);
  - the command word is an expansion (`$c -4`, `` `echo set` -4 ``), or the command is `emulate`, `eval`, `source`, `.`, `alias` or
    `autoload`;
  - it starts a shell that reads its commands from stdin or a script (`… | zsh`, `zsh <<< …`), a shell with an
    unusual flag, or any ksh;
  - it sets `options`, `GLOBIGNORE`, `BASHOPTS`, `SHELLOPTS`, `BASH_ENV`, `ENV`, `ZDOTDIR` or `fpath`, also with
    `read`, `printf -v`, `export` or a `for` loop, defines a function or alias by assignment
    (`functions[f]='set -4'`), or names `.zshenv`;
  - a parameter expansion assigns (`echo "${options[globdots]::=on}"`), or a glob qualifier has `D`;
  - a program the gate doesn't know names a glob option in its arguments.
  - Not counted: an option's name in the arguments of git, gh, grep, echo and similar programs is text, and so are
    `~`, `#` and `^` under the run's own options. So `cat ~/.zshrc~`, `git commit -m "explain setopt"` and
    `setopt nullglob` pass. A `[!]` that never closes is any one character, as zsh reads it.
- **Tests for extracting into protected folders** (`engine/tests/unit/test_secret_glob_and_extract_gate.py`):
  `tar -x -C` and `ditto` into Claude Code's settings folder, a repository's `.git/hooks`, the owner state folder
  and each owner store, or a folder holding one, are denied by the copy and extract judging.
