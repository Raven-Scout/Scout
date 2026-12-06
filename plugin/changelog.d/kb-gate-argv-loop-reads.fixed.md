- In a scheduled run, the KB read gate now judges a program that loops over its operands as it judges one that
  names them (`sys.argv[1]`): `for p in sys.argv[1:]` (also sliced, `sorted(…)`, `enumerate(…)`, `map(Path, …)`, a
  comprehension, or a variable set to the list), Ruby's `ARGV.each { |p| … }` and `for p in ARGV`, Node's
  `for (const p of process.argv.slice(2))` and `.forEach(p => …)`, PHP's `foreach ($argv as $p)`, Lua's
  `for _, p in ipairs(arg)`, R's `for (p in commandArgs(TRUE))`, and Perl's `shift` (`while (my $p = shift)`,
  `open(F, shift)`). Before, the loop's variable was a path built at run time, so
  `python3 - <KB notes> <<EOF … for p in sys.argv[1:]: …` was only recorded as `program_path`, and Perl's
  `open(F, shift)` was not recorded at all. Now a loop that reads KB operands is denied; one that writes each
  operand back, all of them KB notes, is an edit (recorded as `kb_edit`); and one that writes them back with an
  operand outside the KB is denied as a copy out. A loop over operands outside the KB is allowed and no longer
  recorded. A loop over anything made from the operands another way (the lines of a file an operand names, a list
  the program adds to) is still a path built at run time (`engine/scout/kb/program_reads.py`,
  `engine/scout/kb/other_reads.py`).
- The gate's walk now takes the operands an inline program reads (`-c`, `-e`) from the program as it runs as well as
  from the command as quoted, where a loop's `[` and a block's `{` are blanked, so the same program is judged the
  same inline and on stdin (`engine/scout/kb/live_run.py`).
