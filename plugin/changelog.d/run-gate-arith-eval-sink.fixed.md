- **A scheduled run can't hide a KB read in a value the shell evaluates again** (`engine/scout/kb/live_run.py`,
  `engine/scout/hooks/kb_read_gate.py`). Arithmetic reads a variable's value as an expression and bash expands an
  array subscript in it, so `x='a[$(cat <glob for a KB note>)]'; echo $((x))` ran the `cat` while the gate read it as
  quoted data; `(( x ))`, `let`, an integer variable, `[[ $x -eq 0 ]]`, `${b[x]}` and `${s:x}` did the same, zsh
  evaluates `x='$(…)'` in arithmetic itself, and zsh's `${(e)v}` and `${(%)v}`, bash's `${!x}` and `${v@P}`, and
  `[[ -v $x ]]` read a value again outside it. Now the gate denies a command in which arithmetic or one of those
  expansions reads, by name or through another variable's value, a variable whose value holds a `$`, a backtick or
  a process substitution as written, or one the gate can't read (a command's output but for a number, `read` input,
  `$'…'`); and arithmetic on a command's output or a positional parameter. Counters (`let i=$i+1`), literal numbers
  and numbers from `wc -l`, `grep -c` or `date +%s` stay allowed; no command in 50 recent runs changes verdict.
