- **A scheduled run's read from a folder the gate can't place is judged** (`engine/scout/kb/live_run.py`,
  `engine/scout/hooks/kb_read_gate.py`, `hooks/prefilter.sh`). The KB read gate let a note be read through:
  - A folder the shell builds (`x=$(pwd); cd "$x/knowledge-base"`, `cd "$(pwd)/knowledge-base/<dir>"`,
    `cd "$(git rev-parse --show-toplevel)/knowledge-base/<dir>"`, `cd "$(echo …)"`, `cd ~/"$x"`), one from the
    directory stack (`cd ~-`, `cat ~-/<note>`, `pushd +1` after a rotation), or `cd -` before the command's own
    first `cd`. A relative read from such a folder, in the command or in the code it runs (`| sh`, `| eval sh`,
    `| (true; sh)`, `sh <<<`, a function's body, `$(…)`), is now a KB read when some KB path ends with what it
    names past the part the gate can't work out (`knowledge-base/projects/<note>.md`, `<note>.md`, `p*/<note>.md`),
    matched as the disk compares names. `~+`, `~-` and `cd -` are placed from the folders the gate tracks.
  - A shell's script word placed somewhere other than it is spelled: relative to a folder under `/dev`
    (`cd /dev && bash stdin`, `cd /dev/fd && bash 0`, `source stdin`), from `~-` after `cd /dev; cd -`, or
    climbing to `/` (`bash ../../…/dev/stdin`, `dev/fd/0`, `dev/std?n`, `*/stdin`, `~/../../dev/stdin`,
    `"$HOME/../…/dev/stdin"`, `"$TMPDIR/../…/dev/stdin"`, `d=../..; bash "$d/dev/stdin"`). Each is placed against
    the folder it runs in, the run's home or the tracked folders before it is matched against stdin and the
    descriptors; past a part the gate can't work out, what follows (its leading `..` steps dropped) is matched
    under `/`, `/dev`, `/dev/fd`, `/proc/self` and `/proc/self/fd`. `..` steps are now folded one at a time
    (`/a/../..` was read as `/a`).
  - A `cd` the walk doesn't follow (in a group, a branch or a loop, in `eval`'s text or a function's body, behind
    `builtin`, `time`, `noglob`, `nocorrect`, `-` or `repeat`, spelt with quotes or backslashes as `c\d` or
    `ev''al 'c''d -'`), or code the shell sources from stdin, a pipe, a device or `<(…)` or keeps in
    zsh's function table (`functions[…]=`, `functions+=(…)`): the folder after it is one the gate can't place. So are `cd` after `CDPATH`/`cdpath` is set
    anywhere in the command, a pushd stack entry in a read word (`~1`, `~+1`, `~-1`, `$dirstack[1]`), and `~name`
    after `hash -d`.
  - Code a segment runs (`bash -c 'bash stdin'`, `eval`, a function, `env`/`timeout` before a shell) reads what
    is piped in and each of the segment's here-strings and here-documents, as zsh feeds it all of them. Other
    programs (`timeout 120 python3 - <<'EOF'`) keep the pipe.
  - A device path in another letter case (`/DEV/stdin`: APFS ignores case), or behind any run of
    `/System/Volumes/Data` and `/Volumes/<name>` folders that link to `/`, once its `.` and `..` steps are taken,
    is matched as the device.
  - The prefilter now hands `cd -`, `cd +N`, `pushd ±N` and `popd ±N` to the gate.
- **A child shell's `$OLDPWD` is its own folder or the caller's.** zsh exports `$OLDPWD`, which dash, ksh and a
  newer bash keep, while zsh sets its own: a child's code (`sh -c`, `| sh`, a wrapped shell) is judged from both,
  in one walk. When the command may carry the caller's `$OLDPWD` in a form the gate doesn't follow
  (`$OLDPWD[1,-1]`, `~-` as an argument or a value, `$dirstack[1]`, `${(P)n}`, `$(cd -; pwd)`), a read whose
  first part is any variable but `$HOME`, `$TMPDIR` or `$SCOUT_DATA_DIR` is judged as one from a folder the gate can't place.
- **A bare `pushd` lands on the stack's top** (bash and zsh swap the two): the gate took it as a folder it
  couldn't place, which the new rule above would have read as any KB folder.
