- **A scheduled run can't hide a KB read in a value it expands into `eval` or a nested shell's program**
  (`engine/scout/kb/live_run.py`, `engine/scout/hooks/kb_read_gate.py`). The shell expands `$v` in `eval "echo $v"`
  and `bash -c "echo $v"` before it parses the program, so `v='$(cat <glob for a KB note>)'; eval "echo $v"`, or
  `v='; cat <glob>'`, ran the `cat` while the gate read it as quoted data. The same held for `sh -c`, `zsh -c`, `trap`,
  `emulate -c`, a shell fed on its stdin (a pipe, a here-string, an unquoted here-document, `bash -s`, `/dev/stdin`,
  `source <(…)`), `env -S`, and a command word the gate can't read (`$c "echo $v"`). The gate now allows an expansion
  in that text only when it knows the value holds no code: a number, `HOME`, `USER` or `TMPDIR`, or a variable the
  command sets only to plain literal text (letters, digits, spaces and `_./@%+,:=^-`, no quote, operator, glob or `$`)
  or to other such values. Anything else is denied: a command's output but for a number, `read` input, a positional
  parameter, `PWD`, a loop over a glob, a value a builtin sets, `${…}` with an operator or flag, and an expansion that
  joins with the text beside it into a substitution. So are an unquoted glob in a word the shell parses again
  (`eval echo docs/*`), `{}` or xargs' `-I` string inside a `-c` program behind find, xargs or parallel (a file name
  put into code), a `((` that isn't arithmetic (bash and zsh run it as nested subshells), and an unquoted script
  operand (`bash $f`, which may split into `-c` and a program). A coprocess that is a shell or an interpreter
  (`coproc bash; print -p '…'`) is denied outright: what the command writes to it runs as code. A single-quoted
  program (`bash -c 'echo "$v"'`), an escaped `\$v`, a value passed as an argument (`bash -c '…' _ "$v"`,
  `-exec sh -c '…"$1"' _ {}`), a script's path (`bash "$f"`, `bash scripts/$s.sh`), a quoted here-document and values
  such as `v=docs` or `d="$HOME/x"` stay allowed.
