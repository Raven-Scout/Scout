- **A scheduled run's write is judged through the programs that run it** (`engine/scout/kb/live_run.py`). The
  write judge stripped only bare modifiers (`sudo`, `nice`, `xargs`, …) before the program it judged, so a write
  behind `env`, `nohup`, a launcher (`timeout 5`, `stdbuf -o0`, `caffeinate`, `arch`, `sandbox-exec`,
  `parallel`), a modifier's own options (in `nice -n 5 tee .git/config`, `-n` was taken as the program) or
  `find -exec` reached `.git/hooks`, `.git/config` or the shell's startup files unjudged (security review of
  #842, F11). The judge now walks past each of them with its options and their values, the way the read gate
  does, and past `doas`, `taskpolicy`, `chrt`, `flock`, `watch`, macOS's `lockf` and Homebrew's `genv`, `gnice`,
  `gxargs` and `gtime` too, a GNU runner's long options by any unique prefix as getopt reads them (`timeout --sig
  KILL 5`, `genv --chd=DIR`; an unknown one fails closed): `env -C DIR` (and `sudo -D`, `parallel --wd`) moves
  the folder a relative path lands in, `env -S '…'` (with BSD env's `\_` as a space, its words env's options
  again) and `flock -c '…'` are judged as the command in their string, and a runner's own output file (`time -o`,
  `parallel --joblog`, below `--results`) is a write, as is each file `sudo -e` edits. Each command a wrapper runs
  is then judged in full, as a command of its own in the folder it runs in, so `env -C ~ sh -c '…'` and `find …
  -exec awk 'BEGIN{system(…)}' ';'` are judged as their bare forms are, and a shell's `-c` program has the words
  after it as its `$0`, `$1`… (`sh -c 'cp x "$1"' _ ~/.zshrc`, also on its own). Runner options are read
  getopt-style everywhere the run gate looks for a command word, so `sudo -uroot cmd` no
  longer takes `cmd` as an option's value, a bundle is each of its letters (`xargs -0n1` is `-0` and `-n 1`),
  and xargs's `-i`, `-e` and `-l` take only an attached value.
- **A find's `{}` is each file it matches** (`engine/scout/kb/live_run.py`, `engine/scout/kb/hook_paths.py`).
  `find`'s and `fd`'s commands are judged each up to its `;` (macOS find ends one at any word that starts with
  `;`) or `{} +`, read strictly. A command's `{}` stands for each path the find matches, and `-delete` removes
  each: the gate walks each starting point as find would (its `-maxdepth`, `-mindepth`, `-name`, `-iname`,
  `-path` and `-L`; bfs's starting points anywhere, `-rm` and `-exclude`), and judges each match, or the folder
  holding it for `-execdir` (where `{}` is `./NAME`, and a linked folder is where the link leads, so `..`
  climbs from there), at any depth, against the protected paths and any repository's `.git`. A removal is
  judged as `rm` is: any repository's git dir, its hooks or its config, not git's housekeeping files
  (`index.lock`, `objects/`) nor a whole repository. A pattern fnmatch reads otherwise matches anything, and a
  test's variables, and an action's (`a=-delete; find x $a`), are put in; a word the gate can't read
  (`$(echo -delete)`) is judged as a starting point and as a removal of what the others match. Past a starting point too big to walk in time, or not there yet, the gate judges only
  the protected paths under it that the find's tests could reach (by a path part its `-name` or `-iname`
  fits, or a protected folder whose contents a name test could match; a test it can't read counts as one
  that could), and denies with that path's reason, so `find "$TMPDIR" -name 'x-*.json' -delete` passes beside
  a repository's `.git`; a removal whose names can be a git dir's, its hooks' or its config's is denied there,
  since where the repositories are is unknown. `find -fprint`, `-fprintf` and `-fls` write their file.
- **xargs and parallel are judged with what they are given** (`engine/scout/kb/live_run.py`): the words an
  `echo` or `printf` before them prints, a path below each folder a lister before them prints, or, from
  anything else (`-a FILE`, `::::`), a path the gate can't resolve, so `echo ~/.zshrc | xargs cp /tmp/x` is
  denied, while a copy's literal destination still holds `ls notes | xargs -I{} cp notes/{} /tmp/n/`. Input is
  cut as xargs cuts it: at blanks, with its own quotes and backslashes taken off (an unclosed quote fails
  closed); `-I` a whole line, with its blanks dropped at the start and at both ends; `-0` at NULs, which
  `printf` keeps. Input the gate can't read run as a command, or as a `mv -t DIR` or `rsync
  --remove-source-files` source it takes away, fails closed. parallel's `:::` arguments go into its `{}` (and
  each `--colsep` column), a one-word command is a command line, `--tmpdir` is a folder it writes below, its
  long options are read by unique prefix (`--wor`), and with no command each argument is a command.
- **A shell script's arguments follow its `shift` and `set`** (`engine/scout/kb/live_run.py`): `sh -c '…' _ A
  B` is judged once for each number of arguments a `shift` may drop, and `sh -s A <<< '…'` gets its arguments
  too; a script that sets its own (`set -- …`), or uses them in a form the gate can't fill (`$@[1]`, `$#` in an
  `eval`), fails closed. `set -e`, `set +e` and `set -o pipefail` set options, not arguments.
- **Round 3 of #855's review** (`engine/scout/kb/live_run.py`, `engine/scout/hooks/kb_read_gate.py`). A `set`
  given any word past its options sets the script's arguments (`set -e -- "$2"`, `set -o errexit -- x`), and
  `shift` and `set` are found with their quotes gone (`sh""ift`, `s\hift`); a function's `$1` is its call's. A
  shell that runs its stdin gets its arguments past `--rcfile`/`--init-file` and their values, and as `sh
  /dev/stdin A`. zsh's `echo` reads backslash escapes with no `-e`, so its text is judged as written and with
  them read, for xargs, a shell fed from it, and the read gate (`echo 'knowledge-bas\x65/a.md' | xargs cat`).
  xargs input is cut at any blank or NUL, and also read loosely (a backslash-newline joins its lines); each
  reading is a command of its own; where it is cut into several commands (`-n`, `-L`, `-E`, `-s`; parallel's
  `-N`, `-X`, `-m`) any argument may be the last. `find … -exec … {} +` is judged given every match, so one can
  be `cp`'s destination. A removal takes any repository's git dir, hooks or config by any spelling (`R/.git/`,
  `R/.git//hooks`), each glob match (`R/.g*`) and each brace word (`R/{.git,src}`), and `rsync
  --remove-source-files` from a folder takes all below it. parallel combines its `:::` lists, reads `-C` as
  `--colsep`, runs what `--pipe` feeds a shell, puts what the gate can't work out for any replacement string but
  `{}` and `{N}` (`{.}`, `{//}`, `{=…=}`, `--plus`'s, `--rpl`'s), takes `--replace R` and `-i R`, and `sem` is
  `parallel --semaphore`. An `-execdir` command's `cd ..` or `$PWD` climbs from where its folder's link leads.
  `printf 'a\0' | xargs -0 cat` no longer fails closed on the NUL, and `find R -delete` with nothing to narrow it
  is judged as `rm -rf R` is.
- **Round 4 of #855's review** (`engine/scout/kb/live_run.py`). A computed command word (`c=set; $c -- "$2"`) or
  zsh's `$argv` leaves a script's arguments unknown, and an unknown `"$@"`, `${@: -2}` or `$argv` is two words, so
  `find … -exec bash -c 'cp "${@: -2}"' _ {} +` still has a destination. BSD xargs' `-J` (and `-I`) appends its
  input when its string isn't in the command, any of it a possible last word. A `cd` to `$PWD`, `$(pwd)` or
  `$(pwd -P)` lands in the command's own folder (an `-execdir` command's real one); after one the gate can't
  place there (`"${0%/*}/.."`), or with `CDPATH=` before it, where it lands is unknown. parallel takes its
  `--header`, `--trim`, `--arg-sep`, `--arg-file-sep` and `--id` values (full names too, not only
  abbreviations), reads a `--colsep` other than plain text or a plain class as unknown columns, unwraps
  `--pipe`'s launcher (`env sh`, `'sh -s'`) and treats an interpreter or a shell given a script as running
  what it can't read, and `--spreadstdin` is `--pipe`. `niceload` is a launcher, `parsort -o` writes its file,
  and a NUL BSD xargs drops from a name (`.zsh\0rc`) is read both ways.
- **Round 5 of #855's review** (`engine/scout/kb/live_run.py`). xargs `-J` cuts its input at blanks and puts
  every argument where its string is; with `-J` or `-I` and a batch (`-n`, `-L`), any argument may be the last
  there. zsh's flagged `${(@)argv}` and an array a script builds from its arguments (`a=("$@"); "${a[@]}"`)
  spread them too. In a command run from a find's folder, `$PWD` with an operator (`${PWD%/*}`, `$PWD:h`) is
  unknown, for a `cd` and for a path written. parallel's `--pipe` keeps a command line's own arguments
  (`--pipe 'bash -s' A` gives `$1`), runs a non-shell command line it splits (`--pipe 'xargs cp x'`) on what is
  piped in, takes `--recstart`/`--recend` values, and is read by any prefix (`--pip`, `--pipe-part`).
- **A copy program's options that run a command are judged as commands** (`engine/scout/kb/other_reads.py`).
  Each `COPY_PROGRAMS` row now names its command options, and their values are judged as tar's `-I` and
  `--to-command` were: rsync's `-e`/`--rsh` and `--rsync-path` (and `RSYNC_RSH`), scp's `-S` and `-o
  ProxyCommand=`/`LocalCommand=`/`KnownHostsCommand=`/`Match exec`, zip's `-TT` and `--unzip-command`, cpio's
  `--rsh-command`, and tar's `--info-script`/`-F`, `--new-volume-script`, `--rsh-command`, `--rmt-command` and
  `--set-mtime-command` besides (F12), each also when abbreviated (`--rsync-p=…`). ssh's and sftp's own commands
  (`-o ProxyCommand=…`, sftp's `-S` and `-D`) are judged before ssh's verdict that it detaches, which `rsync -e
  'ssh …'` let by, and ssh's `-E` log and an `-o UserKnownHostsFile=` file are writes.
