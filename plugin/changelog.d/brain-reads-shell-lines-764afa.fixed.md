- A run that reads part of its instructions through the shell now gets those lines and sections recorded (#930,
  `engine/scout/brain_shell.py`). Before, one `grep` or `sed` of the brain file made `scoutctl brain-reads` drop
  everything else the run had read of it. The lines of `sed -n 'A,Bp'`, `head`, `tail`, `cat` and `grep -n` / `rg -n`
  are now found, and count only where the recorded output shows them. Commands that return none of the text (`wc`,
  `grep -c`, `ls`) count as mentions. A command that can't be followed (a loop, a variable, a pipe that reshapes the
  text) still leaves the file's totals unknown, but what the run is known to have read is kept apart, as
  `lines_read_at_least` and `sections_at_least` in `.scout-logs/brain-reads.jsonl`. `scoutctl runs --json` has the
  first, and `scoutctl brain-reads summary` counts such runs as "known in part". Older rows still read as before.
