- **A compound command or function call fed from a process substitution is judged as one piped into**
  (`engine/scout/kb/live_run.py`). The KB read gate denied `sh < <(printf 'cat <note>')` but let a scheduled
  run read a note through a compound command fed the same way, which zsh hands to every command in it:
  `while true; do sh; break; done < <(…)`, `for`, `until`, `if … fi`, `case … esac`, `{ sh; }`, `( sh )`,
  `{ …; } always { …; }` and anonymous functions, with `< <(…)`, `<> <(…)`, `< =(…)` or zsh's `<<(…)`, on stdin
  or another descriptor a command in it reads (`{ sh <&3; } 3< <(…)`, `{ exec <&3; sh; } 3< <(…)`). Such a
  command is now read as its substitution's command piped into it (`printf 'cat <note>' | while …; done`), so a
  shell, `bash -s`, `source /dev/stdin` or `eval "$(cat)"` in it is judged on what it gets. So is a function's
  body when its call is fed one (`f() { sh; }; f < <(…)`), as it was for a here-string. A substitution of several
  commands, or one beside a here-string, a pipe or another substitution, is one group the gate can't read: a shell
  given it is refused. So is one feeding a compound command whose text holds a comment or a `case` command, whose
  `)` the gate may misplace. A plain `sh <> <(…)` is judged as `sh < <(…)` is: `<>` opens its file for reading
  too. `while read l; do …; done < <(ls)` and other loops that only read the text are allowed as before.
  `repeat N do …; done` is fed the same way; its body is judged on what it gets once the gate reads a repeat
  loop's feed (#1049).
