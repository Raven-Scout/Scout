- **Three ways round the scheduled-run KB read gate are closed** (found by the security review of #820, round 10;
  each was open on main too).
  - **zsh's clobbering redirections** (`engine/scout/kb/live_run.py`). `>! x cat knowledge-base/top.md; cat x` was
    allowed: the run gate read `>!` as `>` with the target `!`, so `x` became the command and the read went
    unjudged, and it split `>&|` as a pipe. The same held for `>>!`, `>>|`, `>&!`, `>&|`, `&>!`, `&>>!`, `>>&!` and
    `1>!`. Both gates now build their redirection regex from one operator table
    (`engine/scout/kb/shell_syntax.py`, new), so they can't drift again; a file descriptor is one ASCII digit at a
    word's start, and a compressor's `>! f` counts as its output file.
  - **A bracket negated with `^`.** `cat k[^x]owledge-base/top.md` was allowed: the shell negates a bracket with
    `^` as well as `!`, and Python's `fnmatch` and `glob` only with `!`. Every glob the gate expands or matches
    (paths, ugrep's include filters, git pathspecs, `${var%pattern}`) is now read the shell's way.
  - **A relative path through a link already on disk** (`hooks/prefilter.sh`). With `kk -> knowledge-base` in the
    run's folder, `cat kk/top.md` was denied by the gate but never reached it: the shell pre-filter saw plain words
    that spell no KB path. A command that names a symbolic link in the folder it runs from, in any letter case and
    through quotes or backslashes, now goes to Python. A folder with no links costs nothing more; one with links
    costs one `grep`. A link further down the tree, or one made and used in the same command, is not seen by this
    rule (making a link into the KB is the planting rule's to deny).
