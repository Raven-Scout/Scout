- **A scheduled run's shell program is read wherever its words put it** (`engine/scout/kb/live_run.py`). The KB
  read gate let two kinds of shell program through unread:
  - A script given as a process substitution: `sh <(printf 'cat …')`, `. <(…)`, `source <(…)`, `bash <(echo …)`,
    `bash -x <(…) a`, zsh's `sh =(…)` and `sh <<(…)`, a brace word holding one (`sh {<(…),}`), a shell or
    `source /dev/stdin` reading one as its stdin (`sh < <(…)`, also `source -- /dev/stdin`), a startup file (`bash --rcfile <(…) -i`,
    `--init-file`, `BASH_ENV=<(…)`, `ENV=<(…) sh -i`, also under `env`), and `python3 <(…)`, `python3 - <
    <(…)`, `perl <(…)`, `uv run python <(…)`. A shell's is now judged as its writer piped into it is (`printf …
    | sh`): what `printf` and `echo` print, their escapes decoded, is the program, with the shell's own
    arguments as its `$1`…. An interpreter's is judged as the inline program those print, decoded (`python3 -c
    …`, `perl -e …`), so it gets the same checks as one written inline. Any other writer (`cat`, `curl`,
    `base64 -d`, a pipeline ending in `tr`, several commands) is one the gate can't read, and is refused, and so
    is a script word that may name a substitution through a variable (`for s in <(…); do sh $s; done`,
    `a=<(…) sh -c 'sh $a'`), or may name stdin when that is one (`x=/dev/stdin; sh $x < <(…)`). An fd path is
    read with its slashes and `.` steps folded (`/dev/fd//63`, `/dev/./stdin`, `/dev/fd/00`, `/../dev/stdin`), and a shell or
    `source` given stdin's device that way or through a variable (`d=/dev; bash "$d/stdin"`,
    `d=/dev/fd/; bash "${d}0"`) runs its stdin as commands; a variable that names another device is refused, and so is a glob or brace word
    that may name a path under `/dev` or `/proc` (`/dev/std?n`, `/dev/**/stdin`, `/dev/fd/[3]`, `/dev/{stdin,}`). An interpreter's options are read
    as far as the gate models them (all of Python's; each other's inline-program and a few plain flags), and past
    one it doesn't (`ruby -E UTF-8`, `node --title t`, `php -d x=y`, a script-running module such as `python3 -m
    cProfile`, or a value of one that loads code such as `node -r <(…)`), every substitution is judged as a
    script it may run, as the inline program it decodes to without the interpreter's options (`python3 -c …`).
    `bun run <(…)` and `bun --silent run <(…)` are read as `deno run <(…)` is. zsh's `=(…)` is now read as a process
    substitution wherever it starts a word, and its `<<(…)` as `< <(…)` wherever it stands outside quotes.
  - A `-c` program behind options the gate miscounted: zsh's glued `-oNAME` (`zsh -oextendedglob -c …`),
    `-c -` and `-c --`, and clusters with an option value (`bash -euo pipefail -c …`). The gate now reads
    options as each shell does (zsh takes the rest of `-oNAME` as the name; bash and dash take the next word
    for each `o`/`O`; `sh` and `ksh` both ways), and refuses the call when a word before the program holds an
    expansion it can't fill in (`-o$o`, `--${o}glob`, a backquote or `$(…)`), or when the word in its script's
    place holds one that may expand to options: an unknown `$f` with words after it, a positional the commands may set (`f() { bash "$1"; }; f -s`, zsh's `() { … } -s` and `$argv`, a `for x;`
    loop's variable, `f() { . "$1"; }; f /dev/stdin`), an array's or the
    arguments' words (`f=(-c …); zsh $f[@]`, `${f:-x}`, `${(Q)f}`, `set -- -c …; zsh "$@"`), zsh's splitting
    forms (`$=x`, `${(s:,:)x}`)
    or a command substitution's output (`zsh $(printf -- '-c …')`). A script word that starts with a literal
    (`./$f`) or a variable and a `/` (`"$HOME/x.sh"`) is still read as a script, a variable the command set is
    read with its values (`f=x.sh; bash "$f"`, `o=extendedglob; zsh -o$o -c 'echo hi'` stay allowed), and so is
    a glob that can only name a script (`for f in *.sh; do sh "$f"; done`).
