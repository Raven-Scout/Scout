- **A scheduled run's gate judges the program a runner really runs when one of the runner's words is an empty or split
  variable.** The shell drops an unquoted expansion that is empty, so in `X=; nice -n $X 5 cmd` nice takes `5` as its
  value and runs `cmd`, while the gate judged a program named `5` and let the command through. The gate now judges
  each way the shell may read the words between a runner (`nice`, `env -u`, `timeout`, `xargs`, `stdbuf`, `sudo`,
  `flock`, `uv run`, also inside `find -exec` and `fd -x`) and its program: gone (`$X`, `${X:-}`, `$(true)`, `"$@"`, a
  pattern that matches nothing), emptied (`-n$X`), or split into several (`X="5 cmd"`, `{5,cmd}`). A value is read the
  same way in any form (`${X:-1}`, `${a[@]}`, zsh's `$=X`, `$(echo 5 cmd)`), and so is an argument given to a function,
  `sh -c` or `set`. Where a `sh -c` program can be read several ways (a split argument, a `shift`), each is judged from
  the folder the shell starts in, and a `shift` moves the arguments from where it stands, in a function too. The command is refused when any reading is, or when there are too many to check. Ordinary
  commands such as `timeout $T cmd` and `nice -n $N cmd` still run: a reading the runner itself would reject isn't
  counted, nor is an empty reading of a quoted variable or of one the command has set.
