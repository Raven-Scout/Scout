- **A scheduled run can't hide a KB read in a program word that IFS splits** (`engine/scout/kb/live_run.py`,
  `engine/scout/hooks/kb_read_gate.py`). The gate filled in `$x` and split its value at whitespace, so
  `IFS=,; x="cat,<KB note>"; $x` (and `eval $x`, or `IFS=:`, or `sqlite3,-init,<file>`) looked like one program named
  `cat,<KB note>` while the shell ran `cat <KB note>`. Now, in a command that names IFS anywhere (also spelled
  through quotes, a backslash or `$'…'`), a program word holding a variable is denied as one built at run time, as
  `$(which …)` already is. `IFS=, read -r a b <<< "$line"` and `for f in $list` stay allowed: their programs are
  written out.
