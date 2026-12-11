- **A scheduled run can't hide a KB read in a value it expands into `eval` or a nested shell's program**
  (`engine/scout/kb/live_run.py`, `engine/scout/hooks/kb_read_gate.py`). The shell expands `$v` in `eval "echo $v"`
  and `bash -c "echo $v"` before it parses the program, so `v='$(cat <glob for a KB note>)'; eval "echo $v"` ran the
  `cat` while the gate read it as quoted data; `sh -c`, `zsh -c`, `trap "…"`, `emulate -c` and a shell behind `env`,
  `timeout`, `find -exec` or `xargs` did the same. Now the gate denies a command in which `eval`'s words, a shell's
  `-c` program, `trap`'s command or `emulate -c`'s code expand, unquoted or in double quotes, a variable whose value
  holds a `$`, a backtick or a process substitution as written, or one the gate can't read (a command's output but
  for a number, `read` input, `$'…'`), by name or through another variable's value; or expand a command's output or
  a positional parameter there directly. A single-quoted program (`bash -c 'echo "$v"'`), an escaped `\$v`, a value
  passed as an argument (`bash -c '…' _ "$v"`) and values with no code in them (`v=docs`, `d="$HOME/x"`) stay allowed.
