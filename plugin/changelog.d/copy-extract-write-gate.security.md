- **A scheduled run's copy or extract program can't write a protected path** (`engine/scout/kb/other_reads.py`,
  `engine/scout/kb/live_run.py`, `hooks/prefilter.sh`). The run gate judged writes by cp, install, ln and rsync only,
  so `ditto`, `cpio -p`, `pax -rw`, `tar -x -C`, `unzip -d`, `scp`, `bsdtar -x`, `7z x -o` and Homebrew's GNU names
  (`gcp`, `gmv`, `ginstall`, `gsed`, …) wrote into the vault's `.git/hooks` or `.git/config`, Claude Code's settings,
  the shell's startup files or Homebrew's `bin` unjudged (security review of #817, round 8). One table,
  `COPY_PROGRAMS`, now gives each copy and extract program's sources to the read judges and its destinations to the
  write judge, which sends them through the same protected-write rules as every other write. An extract (or `ditto`,
  or a copy of a folder's contents) may write anything below its folder, so a folder that is or holds a protected path
  is denied, and so is any extract that keeps absolute member paths (`tar -P`, `bsdcpio --insecure`, `unzip -:`, `7z
  -spf`). A `host:path` operand of scp or rsync is judged as that path under your home, since the host may be this
  one. A folder inside any repository's `.git`, holding one, or one level above one (the engine-change flow's clones,
  the engine checkout) is denied too. `split` and `csplit` are judged by their output prefix: one that could complete
  a protected name in its folder (`~/.zshr` makes `~/.zshrc`), or that is inside any repository's `.git`, is denied,
  and `split --filter` is judged as a command. `--help` or `--version` doesn't turn the judging off. An abbreviated
  long option is read as the option it stands for (`tar --dir=` is `--directory`, `cpio --pass` is `--pass-through`),
  and one that could stand for several is denied. A folder named through `..` is judged where it lands, and a `.git`
  spelled in any letter case counts, as does writing a `.git` pointer file or anything inside a `.git` folder.
  bsdtar's `--cd`, zip's `--output-file` and log file, ditto's `--outBom` and `--keepBinariesList`, rsync's
  `--write-batch` (and a relative `--backup-dir` or `--partial-dir`, below the destination too), the folder rsync's
  `--files-from` copies into, GNU tar's `--one-top-level`, `--index-file` and `--volno-file` are destinations too, and
  zip's `-b` and rsync's `-T` folders each take one new file. `cp --parents` and `rsync -R` are judged where the
  source's whole path lands below the target (and, for rsync, the part after a `/./`), `cp -T` as the target itself,
  and a backup (`-b`, `--suffix`) of cp, install, rsync, GNU mv and GNU ln as the replaced file's name and its suffix
  (`--suffix=rc` over `~/.zsh` writes `~/.zshrc`). A GNU backup with no suffix given takes it from
  `SIMPLE_BACKUP_SUFFIX`, which the gate can't see, so it is judged as writing anywhere.
- **An option a copy or extract program doesn't have fails closed** (`engine/scout/kb/copy_options.py`): each
  program's options (long and short, which take a value, which name a written file) are listed from the tools' help
  and man pages, an abbreviation is matched against all of them, and a call that uses an option outside them, or a
  letter its implementations read differently (tar `-L`, `-H`, `-s`, `-W`, macOS `cp -S`, bsdcpio `-f`), is judged as
  writing anywhere. bsdtar's `-W NAME=VALUE` is read as `--NAME=VALUE`, zip's options of more than one letter (`-tt
  DATE`, `-TT CMD`) as whole words, rsync's own `--no-OPTION` forms as options it has, and `rsync --daemon`, whose
  paths come from its config, as writing anywhere. Each is read as part of option parsing, so a word that is another
  option's value (`tar --exclude -W`, `zip -n -tt`) stays that value, and a word after `--` (zip, 7z) is a name. zip's
  two-letter options are read inside a bundle (`-qtt DATE`), and its `-x`/`-i` take a list of patterns, ended by the
  next option or a lone `@`, only when the pattern isn't in their own word. A copy or extract judged as writing
  anywhere is denied as such, not as the first protected path it finds.
- **A user-writable Homebrew `bin` or `sbin` is protected even under a prefix the user can't write**
  (`engine/scout/kb/hook_paths.py`): an Intel Homebrew leaves `/usr/local` root's and gives the user `/usr/local/bin`,
  where the vault's pre-commit hook finds `tr`, `awk` and `git`.
