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
    `builtin`, `time`, `noglob`, `nocorrect`, `-` or `repeat`): the folder after it is one the gate can't place.
    So are `cd` after `CDPATH`/`cdpath` is set anywhere in the command, and a pushd stack entry in a read word
    (`~1`, `~+1`, `~-1`, `$dirstack[1]`).
  - Code a segment runs (`bash -c 'bash stdin'`, `eval`, a function, `env`/`timeout` before a shell) reads the
    segment's own here-string or here-document as its stdin.
  - A device path in another letter case (`/DEV/stdin`: APFS ignores case) or under a `/Volumes/<name>` that
    links to `/` is matched as the device.
  - The prefilter now hands `cd -`, `cd +N`, `pushd ±N` and `popd ±N` to the gate.
- **A child shell's `cd -` stays where it starts.** zsh sets `$OLDPWD` to the folder it starts in and bash and sh
  leave it unset, so `sh -c 'cd -; …'`, `| sh` and a wrapped shell never go back to the caller's `$OLDPWD`; only
  the same shell's code (`eval`, a function, `$(…)`) does. The gate denied such a child's read of a note there.
  Text, stdin or an exported variable the caller expanded first (`printf "cat $OLDPWD/…" | sh`, `sh -c "cd
  $OLDPWD; …"`, `export o=$OLDPWD; sh -c 'cat $o/…'`, an unquoted here-document) is still judged with the
  caller's `$OLDPWD` too, whenever the command names it.
- **A bare `pushd` lands on the stack's top** (bash and zsh swap the two): the gate took it as a folder it
  couldn't place, which the new rule above would have read as any KB folder.
