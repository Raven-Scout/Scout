- **The KB read gate refuses a run's command that binds a command name to a file or to text**
  (`engine/scout/kb/live_run.py`, `hooks/prefilter.sh`). zsh's `hash NAME=PATH` gives any program a new name,
  and the gate judges a program by its name: `hash s=/usr/bin/sqlite3; echo '.shell …' | s :memory:` ran
  sqlite3's `.shell`, which the gate refuses by the name `sqlite3`. The PATH check refused a binding only to a
  file the run could write. A command that binds a name is now refused whole as a command word built at run
  time. That covers `hash NAME=PATH`, bash's `hash -p PATH NAME` and its `BASH_CMDS` table, zsh's
  `commands[NAME]=…`, `commands+=(…)` and `${(AA)commands::=…}` with any flags, an alias (`alias NAME=…`,
  `alias -g`/`-s`, zsh's `aliases` tables and bash's `BASH_ALIASES`, which `eval`'s text expands), zsh's
  `functions` table, `enable -a`/bash's `enable -f` naming a builtin, and bash's namerefs (`declare -n`,
  `local -n`, or an option the shell fills in, such as `declare -$o`), which may name a table, and a
  declaration whose value the shell splits into more arguments (`builtin declare y=$v`, zsh's `typeset y=$=v`).
  A bare `local x=$1` or `export FOO=$HOME` stays allowed, but not a declaration spelled with quotes or a
  backslash (`ty''peset`, `ex''port`), nor one whose name or `=` is (`export "y="$v`), nor zsh's `disable -r` or
  bash's `enable -n local`, after which the shell may split the bare one too, nor one whose word a glob fills in
  (`export ali^z`, `export ali(a|ases)\[x\]=sh`). An argument that is one double-quoted string with only plain
  variables or a plain default (`export "FOO=$HOME"`, `export "FOO=${BAR:-x}"`) stays allowed, and so does a
  `${…}` with quotes inside (`local x=${1:-"a b"}`), which stays one word.
  zsh builtins that fill a whole table are refused too (zsh/stat's `zstat -H commands`, `zselect -A commands`).
  It holds when
  `hash` or
  `enable` is filled in from a variable or a loop (`H=hash; $H …`) or given a binding in a variable or a brace list
  (`hash $v`, `hash {c=/x,d=/y}`).
  Plain `hash`, `hash -r`, `hash NAME`, bash's `hash -d NAME`, `alias`, `alias NAME` and a bare `enable -a`
  bind nothing and stay allowed.
