- **A scheduled run's shell program is read wherever its words put it** (`engine/scout/kb/live_run.py`). The KB
  read gate let two kinds of shell program through unread:
  - A script given as a process substitution: `sh <(printf 'cat …')`, `. <(…)`, `source <(…)`, `bash <(echo …)`,
    `bash -x <(…) a`, zsh's `sh =(…)` and `sh <<(…)`, a brace word holding one (`sh {<(…),}`), a shell or
    `source /dev/stdin` reading one as its stdin (`sh < <(…)`), a startup file (`bash --rcfile <(…) -i`,
    `--init-file`, `BASH_ENV=<(…)`, `ENV=<(…) sh -i`, also under `env`), and `python3 <(…)`, `python3 - <
    <(…)`, `perl <(…)`, `uv run python <(…)`. A shell's is now judged as its writer piped into it is (`printf …
    | sh`): what `printf` and `echo` print, their escapes decoded, is the program, with the shell's own
    arguments as its `$1`…. An interpreter's is judged as the inline program those print, decoded (`python3 -c
    …`, `perl -e …`), so it gets the same checks as one written inline. Any other writer (`cat`, `curl`,
    `base64 -d`, a pipeline ending in `tr`, several commands) is one the gate can't read, and is refused, and so
    is a script word that may name a substitution through a variable (`for s in <(…); do sh $s; done`,
    `a=<(…) sh -c 'sh $a'`). zsh's `=(…)` is now read as a process substitution wherever it starts a word, and
    its `<<(…)` as `< <(…)`.
  - A `-c` program behind options the gate miscounted: zsh's glued `-oNAME` (`zsh -oextendedglob -c …`),
    `-c -` and `-c --`, and clusters with an option value (`bash -euo pipefail -c …`). The gate now reads
    options as each shell does (zsh takes the rest of `-oNAME` as the name; bash and dash take the next word
    for each `o`/`O`; `sh` and `ksh` both ways), and refuses the call when a word before the program holds an
    expansion it can't fill in (`-o$o`, `--${o}glob`, a backquote or `$(…)`, an unknown `$flags` before more
    words), may be several words (an array's: `f=(-c …); zsh "${f[@]}"`, `zsh $f`), or is a cluster bash would
    refuse (`-Oextglob`). A variable the command set to a plain word is read with its value
    (`o=extendedglob; zsh -o$o -c 'echo hi'` stays allowed).
