- **The KB read gate refuses a run's command that binds a command name to a file** (`engine/scout/kb/live_run.py`,
  `hooks/prefilter.sh`). zsh's `hash NAME=PATH` gives any program a new name, and the gate judges a program by
  its name: `hash s=/usr/bin/sqlite3; echo '.shell …' | s :memory:` ran sqlite3's `.shell`, which the gate refuses
  by the name `sqlite3`. The PATH check refused a binding only to a file the run could write. Now a command that
  binds a name through `hash NAME=PATH`, bash's `hash -p PATH NAME`, zsh's `commands[NAME]=…` or `commands+=(…)`,
  or `builtin hash`, or that runs zsh's `hash -d` or `enable -a` or bash's `enable -f`, is refused whole as a
  command word built at run time. Plain `hash`, `hash -r` and `hash NAME`
  bind nothing and stay allowed.
