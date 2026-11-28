- **A scheduled run's copy or extract program can't write a protected path** (`engine/scout/kb/other_reads.py`,
  `engine/scout/kb/live_run.py`, `hooks/prefilter.sh`). The run gate judged writes by cp, install, ln and rsync
  only, so `ditto`, `cpio -p`, `pax -rw`, `tar -x -C`, `unzip -d`, `scp`, `bsdtar -x`, `7z x -o` and
  Homebrew's GNU names (`gcp`, `gmv`, `ginstall`, `gsed`, …) wrote into the vault's `.git/hooks` or
  `.git/config`, Claude Code's settings, the shell's startup files or Homebrew's `bin` unjudged (security
  review of #817, round 8). One table, `COPY_PROGRAMS`, now gives each copy and extract program's sources to
  the read judges and its destinations to the write judge, which sends them through the same protected-write
  rules as every other write. An extract (or `ditto`, or a copy of a folder's contents) may write anything below
  its folder, so a folder that is or holds a protected path is denied, and so is any extract that keeps absolute
  member paths (`tar -P`, `bsdcpio --insecure`, `unzip -:`, `7z -spf`). A `host:path` operand of scp or rsync is
  judged as that path under your home, since the host may be this one.
- **A user-writable Homebrew `bin` or `sbin` is protected even under a prefix the user can't write**
  (`engine/scout/kb/hook_paths.py`): an Intel Homebrew leaves `/usr/local` root's and gives the user
  `/usr/local/bin`, where the vault's pre-commit hook finds `tr`, `awk` and `git`.
