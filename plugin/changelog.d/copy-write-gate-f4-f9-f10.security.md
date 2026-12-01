- **The run gate judges a copy where it really lands** (`engine/scout/kb/other_reads.py`,
  `engine/scout/kb/live_run.py`; security review of #842). `cp --parents` and `rsync -R`/`--relative` put the
  source's own path below the target, so that path is judged, not the source's last name. With `-T` the
  target is the copy itself (a tree with `-r`). `rsync --files-from` is judged as writing anywhere below its
  target, since the list names what lands there. A backup (`-b`, `--backup`, `-S`/`--suffix`, BSD install's
  `-B`, `SIMPLE_BACKUP_SUFFIX`) renames what was at the target to its name plus the suffix, so that name is
  judged too, for cp, mv, ln, install and rsync (`gcp -b -S rc x ~/.zsh` made `~/.zshrc`); a
  `SIMPLE_BACKUP_SUFFIX` the gate can't read is denied.
- **scp and rsync remotes that can name this host are read in every spelling**: a bracketed host
  (`[::1]:path`, `user@[::1]:path`) and scp's `scp://[user@]host[:port]/path`, which is judged as both
  `~/path` and `/path`.
- **A write run through `env` is judged as the write it is**: `env cp x <protected file>` and
  `env NAME=value cp …` were read as a call to `env` only, so the copy's target went unjudged.
