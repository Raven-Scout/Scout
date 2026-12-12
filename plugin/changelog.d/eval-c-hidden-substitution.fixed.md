- **A scheduled run can't hide a KB read in a value it expands into `eval` or a nested shell's program**
  (`engine/scout/kb/live_run.py`, `engine/scout/hooks/kb_read_gate.py`). The shell expands `$v` in `eval "echo $v"` and
  `bash -c "echo $v"` before it parses the program, so `v='$(cat <glob for a KB note>)'; eval "echo $v"`, or `v='; cat
  <glob>'`, ran the `cat` while the gate read it as quoted data. The same held for `sh -c`, `zsh -c`, `trap`, `emulate
  -c`, a shell fed on its stdin (a pipe, a here-string, an unquoted here-document, `bash -s`, `/dev/stdin`, `source
  <(…)` or zsh's `=(…)`, or a shell or interpreter inside a `>(…)` the command writes into: `echo "$v" > >(sh)`, where
  only echo, printf, cat and tee may write, and a `<(…)` the writer copies is judged too), `env -S`, and a command word
  the gate can't read (`$c "echo $v"`). The gate now allows an expansion in that text only when it knows the value holds
  no code: a number, `HOME`, `USER` or `TMPDIR`, or a variable the command sets only to plain literal text (letters,
  digits, spaces and `_./@%+,:=^-`, no quote, operator, glob or `$`) or to other such values. Anything else is denied: a
  command's output but for a number, `read` input, a positional parameter, `PWD`, a loop over a glob, a value a builtin
  sets, `${…}` with an operator or flag, and an expansion that joins with the text beside it into a substitution. So are
  an unquoted glob in a word the shell parses again (`eval echo docs/*`, zsh's `(a|b)`, bash's `@(…)`, and `^`, `#` and
  `~` once the command may turn on zsh's extendedglob, however spelled or built, matched by `setopt -m`, through the
  `options` array, or by sourcing a file); `{}` or xargs' `-I` string inside a `-c` program behind find, xargs, parallel
  (any `{…}`, or its `-I` string) or fd's `-x`/`-X`, however the `{}` is quoted (a file name put into code); a `((` that
  isn't arithmetic (bash and zsh run it as nested subshells); an unquoted script operand (`bash $f`, which may split
  into `-c` and a program); and a quoted one followed by words or fed on stdin (`f=-c; bash "$f" '…'`), unless the
  command sets it to a script's path, never a device such as `/dev/stdin`, never `$HOME` with an operator
  (`${HOME:+-c}`) and never a `HOME` or `TMPDIR` the command sets. What a command writes into a `>(…)` that runs code is
  read as that shell's piped input, so a literal or encoded program there (`printf '\143…' > >(sh)`, `echo … | tee
  >(bash)`) is judged as the command it is. A coprocess that is a shell, an interpreter or another code reader such as
  `ed` (`coproc bash; print -p '…'`) is denied outright: what the command writes to it runs as code. A single-quoted
  program (`bash -c 'echo "$v"'`), an escaped `\$v`, a value passed as an argument (`bash -c '…' _ "$v"`, `-exec sh -c
  '…"$1"' _ {}`), a script's path (`bash "$f"`, `f=scripts/x.sh; bash "$f" arg`, `bash scripts/$s.sh`), literal xargs
  input from an `echo` the command doesn't redefine, `HEAD~1` and `issue#12` in bash, a quoted here-document and values
  such as `v=docs` or `d="$HOME/x"` stay allowed.
