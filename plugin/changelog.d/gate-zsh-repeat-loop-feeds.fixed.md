- The scheduled-run KB read gate reads the body of zsh's `repeat N` loop as it reads a `while` or `for` body:
  text piped into `repeat N do sh; done`, `repeat N { …; }` or `repeat N sh` reaches the shell in the body and
  is judged (`printf 'cat <note>' | repeat 1 do sh; done` was let through), as is a short form's own
  here-string (`repeat 1 sh <<< 'cat <note>'`).
