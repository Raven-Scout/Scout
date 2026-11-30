- **A scheduled run's write is judged through the programs that run it** (`engine/scout/kb/live_run.py`). The
  write judge stripped only bare modifiers (`sudo`, `nice`, `xargs`, …) before the program it judged, so a write
  behind `env`, `nohup`, a launcher (`timeout 5`, `stdbuf -o0`, `caffeinate`, `arch`, `sandbox-exec`,
  `parallel`), a modifier's own options (in `nice -n 5 tee .git/config`, `-n` was taken as the program) or
  `find -exec` reached `.git/hooks`, `.git/config` or the shell's startup files unjudged (security review of
  #842, F11). The judge now walks past each of them with its options and their values, the way the read gate
  does: `env -C DIR` (and `sudo -D`) moves the folder a relative path lands in, `env -S '…'` is judged as the
  command in its string, `find -exec`/`-ok` commands are judged each up to its `;` or `{} +` (`-execdir` in a
  starting point's folder and the one holding it), and a runner's own output file (`time -o`, `find -fprint`,
  `-fls`) is a write. Runner options are read getopt-style everywhere the run gate looks for a command word, so
  `sudo -uroot cmd` no longer takes `cmd` as an option's value.
- **A copy program's options that run a command are judged as commands** (`engine/scout/kb/other_reads.py`).
  Each `COPY_PROGRAMS` row now names its command options, and their values are judged as tar's `-I` and
  `--to-command` were: rsync's `-e`/`--rsh` and `--rsync-path`, scp's `-S` and `-o ProxyCommand=`/
  `LocalCommand=`/`KnownHostsCommand=`, zip's `-TT` and `--unzip-command`, split's `--filter`, cpio's
  `--rsh-command`/`--rmt-command`, and tar's `--info-script`/`-F`, `--new-volume-script`, `--rsh-command` and
  `--rmt-command` besides (F12).
