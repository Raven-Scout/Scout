- **A scheduled run can't write through a link it made earlier in the same command** (`engine/scout/kb/live_run.py`).
  The run gate judged a write by its spelling and resolved only links already on disk, so a command that first
  made a link and then copied or extracted through it wrote wherever the link pointed: `ln -s ~/code/repo /tmp/s
  && tar -xf a.tar -C /tmp/s` into a repository's root, `ln -s repo/.git/hooks h && cp x h/pre-commit` into its
  hooks (round-2 security review of #842). The links a command makes (`ln` and `gln`, symbolic or hard, `link`,
  `cp -s` and `cp -l`) are now kept, and a later write, copy, extract, split or removal whose path crosses one is
  judged at the link's target too, through chains of links of any length and `..`, with a symlink's relative
  target read from its own folder. A link made through or inside an earlier one is kept where that one points,
  and a copy or move (`cp -R|-a|-P`, `mv`, `rsync -a`, `ditto`) takes along the links it carries, made in the
  command or already on disk. A link and a later path match however each is spelled: from the session's folder or
  absolute, with the variables and defaults the gate's own judge fills in (`${x:-h}`), in any letter case, with
  `..` through a folder the command made, or through a folder already on disk under another name (`/tmp` is
  `/private/tmp`); a glob or brace that may name a made link, resolved or as spelled (`/t?p/x`), is refused, and a
  quoted name (`"b (copy)"`) is read literally. A command that makes a link, or extracts, is walked a second time,
  so a write before the link in a loop's text is judged through it too. A write inside a folder the command
  unpacked an archive into (`tar`, `unzip`, `7z`, `cpio`, `pax`, `scp`, `ditto -x`, `hdiutil attach`, `rsync` from another host), earlier in
  the command, or anywhere in one whose parts may run again or at once (a loop, a trap, a later part of a
  pipeline, a process substitution, `eval`, `xargs`, `find -exec`), is refused with its own reason, since what lands there, links
  included, can't be known; removing or moving a file the archive left directly in that folder still passes. A
  destination with a trailing slash (`ln -sfn x h/`) is followed even with `-n`, as BSD `ln` does. The command after
  a `|&` is judged too: the gate read its first word as `&` and skipped it, before this change as well.
  Refused as well: a write through a link whose target the gate can't work out (`ln -s "$(pwd)" s`), and a command
  that makes more than 64 links, whose paths lead to more than 256 places, whose link matching runs past 250,000
  comparisons, or whose copies would read more than 4,096 entries looking for links (each folder on disk read once,
  however it is spelled; past that, what they copy is unknown): a link pointing inside itself, a loop of `ln` or
  `cp -R` over hundreds of values, or copies of a node_modules-sized folder held the hook past its timeout
  (security review of #856). Removing or renaming the link itself (`rm s`, `mv s t`) isn't judged at its target.
  Not covered: links made by an inline program (`python3 -c 'os.symlink(…)'`, `perl`, `ruby`) or zsh's `zf_ln`,
  `rename`, and an `ln`, extract or write behind a launcher (`env`, `timeout`, `xargs … sh -c`, `find -exec sh
  -c`), whose command the gate doesn't walk until the launcher unwrapping in #855 lands.
