- **A copy program that removes its own sources is judged as `rm` is** (`engine/scout/kb/other_reads.py`,
  `engine/scout/kb/live_run.py`). A scheduled run's `rm -r .git/hooks` was denied, but `zip -rm`,
  `rsync --remove-source-files`, `7z a -sdel` and `tar --remove-files` removed the same folder, or a startup
  file, unjudged (security review of #842). Their sources are now removed paths to the run gate, under the
  rules `rm`'s operands go through. Where the names aren't in the command (`zip -m -@`, `tar --remove-files -T
  LIST`, `7z -sdel` with a list file or an include switch) the call is denied. GNU tar's `--add-file=X` is read
  as the operand it names, for removals and for the knowledge-base read rules.
- **Options a copy or extract program reads from the environment are judged as options on its command line**
  (same files). `UNZIP="-d $HOME" unzip -o z.zip`, run from another folder, extracted over the startup files,
  on the command itself or after an `export`. `UNZIP` and `UNZIPOPT` (unzip), `ZIPOPT` and `ZIP` (zip) and
  `TAR_OPTIONS` (GNU tar) are now read as the program reads them, and a value the gate can't read (quoted,
  set by a command, appended to with `+=`, set inside `${UNZIP:=…}` or `${UNZIP::=…}`, or named by any command
  but `export`, `unset`, `echo` and `printf`, as `read`, `printf -v`, `typeset -T` and `zstyle -s` do) is denied. `RSYNC_PARTIAL_DIR` is judged
  as `--partial-dir` is: a folder rsync writes below, under the destination when relative. A variable set
  on `env`, or ahead of `timeout`, `nice` and the other programs that run the next one, counts as one set on the
  command.
- **GNU tar's backup of the archive it replaces is a written file** (`engine/scout/kb/other_reads.py`).
  `tar --backup --suffix=rc -cf ~/.zsh x` renames `~/.zsh` to `~/.zshrc`. That name now goes through the
  protected-write rules, as the backups `cp`, `mv`, `ln`, `install` and `rsync` make already do; with no suffix
  given, `SIMPLE_BACKUP_SUFFIX` picks it, so the call is denied.
