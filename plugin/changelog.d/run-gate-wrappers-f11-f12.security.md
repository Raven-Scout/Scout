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
  holding it for `-execdir` (where `{}` is `./NAME`), at any depth, against the protected paths and any
  repository's `.git`, a removal as a removal. A pattern fnmatch reads otherwise matches anything, and a test's
  variables are put in. Past a starting point too big to walk in time, or not there yet, the gate judges only
  the protected paths under it that the find's tests could reach (by a path part its `-name` or `-iname`
  fits, or a protected folder whose contents a name test could match; a test it can't read counts as one
  that could), and denies with that path's reason, so `find "$TMPDIR" -name 'x-*.json' -delete` passes beside
  a repository's `.git`. `find -fprint`, `-fprintf` and `-fls` write their file.
- **xargs and parallel are judged with what they are given** (`engine/scout/kb/live_run.py`): the words an
  `echo` or `printf` before them prints, a path below each folder a lister before them prints, or, from
  anything else (`-a FILE`, `::::`), a path the gate can't resolve, so `echo ~/.zshrc | xargs cp /tmp/x` is
  denied, while a copy's literal destination still holds `ls notes | xargs -I{} cp notes/{} /tmp/n/`. `-I` takes
  a whole line and `-0` the whole input, and input the gate can't read run as a command fails closed.
  parallel's `:::` arguments go into its `{}`, and with no command each argument is a command.
- **A copy program's options that run a command are judged as commands** (`engine/scout/kb/other_reads.py`).
  Each `COPY_PROGRAMS` row now names its command options, and their values are judged as tar's `-I` and
  `--to-command` were: rsync's `-e`/`--rsh` and `--rsync-path` (and `RSYNC_RSH`), scp's `-S` and `-o
  ProxyCommand=`/`LocalCommand=`/`KnownHostsCommand=`/`Match exec`, zip's `-TT` and `--unzip-command`, cpio's
  `--rsh-command`, and tar's `--info-script`/`-F`, `--new-volume-script`, `--rsh-command`, `--rmt-command` and
  `--set-mtime-command` besides (F12), each also when abbreviated (`--rsync-p=…`). ssh's and sftp's own commands
  (`-o ProxyCommand=…`, sftp's `-S` and `-D`) are judged before ssh's verdict that it detaches, which `rsync -e
  'ssh …'` let by, and ssh's `-E` log and an `-o UserKnownHostsFile=` file are writes.
