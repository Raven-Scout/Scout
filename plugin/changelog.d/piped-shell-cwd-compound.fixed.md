- The scheduled-run KB read gate judges text piped into a shell in the folder the command's earlier `cd`s left
  it in (`cd <folder> && printf 'cat <note>' | sh` was let through where `cd <folder> && cat <note>` was denied),
  and the same for `$(…)` bodies and function bodies.
- The gate treats every command in a pipeline member that is a subshell, a `{ …; }` group, an `if`/`while`/`for`/
  `until` body, or a function as reading the pipe (`printf … | (true; sh)`, `| { true; sh; }`, `| f`), as it does
  code run with that stdin (`| sh -c 'true; sh'`, `| eval …`, `| timeout 5 sh`, `| env sh`, `| echo "$(sh)"`)
  and what a command writes into `>(…)` (`printf … > >(sh)`, `| tee >(sh)`).
