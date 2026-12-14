- **Scheduled runs can no longer have a search or a pager run files as programs** (`engine/scout/kb/file_runners.py`).
  The KB read gate allowed `rg --pre bash PATTERN docs`, which runs every file it searches as a shell script, and
  `MANPAGER=bash man ./file` (or `man -P bash`, `PAGER=…`), which runs the rendered page: files the run may have
  written, run by a path the gate never reads. It now refuses ripgrep's `--pre` and `--hostname-bin` naming a shell,
  an interpreter or any program it can't read, a `RIPGREP_CONFIG_PATH` the command sets, ugrep's (and so the shell
  snapshot's `grep`'s) `--filter`, `--view`, `--config` and a `--pager` other than cat or less, `ug`, ag's and ack's
  `--pager`, ack's `--ackrc` and `ACK_*` variables, man's `-P`/`--pager`/`MANPAGER`/`PAGER`/`MANOPT`, `-H` and
  `-C`, the formatters macOS's man evals on the page (`NROFF`, `TROFF`, `TBL`, `EQN`, `PIC`, `REFER`, `VGRIND`,
  their per-language forms, `MANROFFSEQ`), less's `LESSOPEN`/`LESSCLOSE`/`LESSKEY*`, `MORE`/`LESS_IS_MORE` and a
  lesskey file or text (`-k`, `--lesskey-src`, `--lesskey-file`, `--lesskey-content`, `XDG_CONFIG_HOME`). It also
  refuses these programs after a `.` or `source` earlier in the same command, however it is spelled (in an `if` or
  `while` condition, after `!` or an assignment, quoted or escaped, or from a variable), or anywhere in a command
  with a loop, a trap or a function, which may run the source first; since the file may set any of those
  variables. It refuses them given a word the gate can't fill in with plain words where an option may be (a
  command's output, a `read`, `printf -v` or `typeset -l` name, an array or a copy of one, `"$@"`, a `${X…}`
  modifier or zsh's `$f:t` and `$f[…]`, an unset name, or, once the command changes IFS, any unquoted
  expansion, or a brace list or range that can make an option, such as `{--pre=bash,x}`, or zsh's `{-}` once
  `braceccl` is on, or a name zparseopts or a nameref sets): `rg -e "$p"`, `grep -E '^#{1,3} '`, `docs/{a,b}.md`, words past `--`, a double-quoted
  word that starts as no option does, and a loop's own variable over a folder's glob, double-quoted and set by
  nothing else in the command (`for f in docs/*.md; do grep x "$f"; done`), stay allowed, and a backquote in
  single quotes, or escaped in double quotes, is text to the search. It refuses words xargs or parallel add,
  unless they land past a `--` (`xargs rg PATTERN --`), and counts ripgrep's `--no-config` only as an option.
  Both run gates now read Homebrew's `genv`, `gnice`, `gnohup`, `gtimeout`, `gstdbuf`, `gxargs` and `gtime` as
  the prefixes they are, and `busybox` or `toybox` before an applet as that applet. A variable's words are judged in order
  (`X='--pre bash'; rg $X …` is `rg --pre bash …`). A plain decompressor (`--pre zcat`), a plain pager (`cat`,
  `less -R`) and an empty value stay allowed; `rg --pre ./script` is judged as that script's run. The hook's shell
  prefilter now hands every `man`, `less` and `more` call, a grep's `--filter`/`--pager`/`--view`/`--config`, and any
  mention of those variables to the gate, so forms that name no KB path (`man -Pbash ./x`, `LESSKEY=./k less x`)
  reach it at all.
