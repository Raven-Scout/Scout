- **A scheduled run's `ditto -x` can't write through a folder symlink into a protected path**
  (`engine/scout/kb/hook_paths.py`, `engine/scout/kb/live_run.py`, `engine/scout/kb/other_reads.py`). Unlike
  `unzip`, `tar`, `pax`, `cp -R` and `rsync`, `ditto -x` follows the folder symlinks already in its target: with
  `S/d` linked to `~/.claude`, an archive member `d/settings.json` landed in `~/.claude`, and the run gate, which
  judged the target by its path only, allowed it (security review of #842). The gate now walks the target for
  folder symlinks, follows chains of them, and denies the extract when one resolves to a folder that is, holds or
  is inside a protected path or a repository's git dir. A target with more than 4096 entries or 64 folder
  symlinks is denied as too many to check. Since a symlink made earlier in the same command isn't on disk when
  the gate looks, `ditto -x` is also denied after any step of the same command that could make one (an extract,
  a copy, `ln`, `mv`, an interpreter, a loop, a program the gate doesn't know), and when it is piped into one;
  `mkdir -p out && ditto -x -k a.zip out` and `cd out && ditto -x …` still pass. ditto's plain copy and `-c` are
  judged as before: they don't follow the links.
- **7z's switches and commands are read in any letter case** (`engine/scout/kb/other_reads.py`,
  `engine/scout/kb/raw_read.py`). 7-Zip matches a switch's name without regard to ASCII case and lower-cases its
  command, but the gate knew only `-o`, `-spf` and `-so` in lower case, so `7z x a.7z -O<protected folder>` and
  `7z x a.7z -SPF -o/tmp/s` were judged as extracts into the folder the command ran in. `-O`, `-SPF`, `-SO`, `-W`
  and the commands `X`, `E`, `A`, `U`, `D`, `RN` are now read as their lower-case forms, on the read side too
  (`7z A out.7z <notes>` is a read of those notes).
