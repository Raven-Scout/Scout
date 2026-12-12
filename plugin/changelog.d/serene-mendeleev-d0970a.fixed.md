- **Scheduled runs can no longer have a search or a pager run files as programs** (`engine/scout/kb/file_runners.py`).
  The KB read gate allowed `rg --pre bash PATTERN docs`, which runs every file it searches as a shell script, and
  `MANPAGER=bash man ./file` (or `man -P bash`, `PAGER=…`), which runs the rendered page: files the run may have
  written, run by a path the gate never reads. It now refuses ripgrep's `--pre` and `--hostname-bin` naming a shell,
  an interpreter or any program it can't read, a `RIPGREP_CONFIG_PATH` the command sets, ugrep's (and so the shell
  snapshot's `grep`'s) `--filter`, `--view`, `--config` and a `--pager` other than cat or less, `ug`, ag's and ack's
  `--pager`, ack's `--ackrc` and `ACK_*` variables, man's `-P`/`--pager`/`MANPAGER`/`PAGER`/`MANOPT`, `-H` and `-C`,
  and less's `LESSOPEN`/`LESSCLOSE`/`LESSKEY*`. A plain decompressor (`--pre zcat`), a plain pager (`cat`,
  `less -R`) and an empty value stay allowed; `rg --pre ./script` is judged as that script's run. The hook's shell
  prefilter now hands every `man` call, a grep's `--filter`/`--pager`/`--view`/`--config`, and any mention of those
  variables to the gate, so forms that name no KB path (`man -Pbash ./x`, `LESSKEY=./k less x`) reach it at all.
