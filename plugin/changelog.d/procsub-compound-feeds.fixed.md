- **A compound command fed from a process substitution is judged as one piped into** (`engine/scout/kb/live_run.py`).
  The KB read gate denied `sh < <(printf 'cat <note>')` but let a scheduled run read a note through a compound
  command fed the same way, which zsh hands to every command in it: `repeat 1 do sh; done < <(…)`,
  `while true; do sh; break; done < <(…)`, `for`, `until`, `if … fi`, `case … esac`, `{ sh; }`, `( sh )`,
  `{ …; } always { …; }` and anonymous functions, with `< <(…)`, `< =(…)`, zsh's `<<(…)` or `0< <(…)`. Such a
  command is now read as its substitution's command piped into it (`printf 'cat <note>' | while …; done`), so a
  shell, `bash -s`, `source /dev/stdin` or `eval "$(cat)"` in it is judged on what it gets. A substitution of
  several commands, or one beside a here-string or another substitution, is one group the gate can't read: a shell
  given it is refused. A compound command both piped into and fed a substitution is refused. `while read l; do …;
  done < <(ls)` and other loops that only read the text are allowed as before. `repeat N do …; done` is fed the
  same way; its body is judged on what it gets once the gate reads a repeat loop's feed (#1049).
