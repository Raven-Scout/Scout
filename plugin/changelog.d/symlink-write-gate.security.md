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
  absolute, with the variables and defaults the gate's own judge fills in (`${x:-h}`), in any letter case, or
  through a folder already on disk under another name (`/tmp` is `/private/tmp`); a glob or brace that may name a
  made link is refused. A command that makes a link is walked a second time, so a write before the link in a
  loop's text is judged through it too. Refused as well: a write through a link whose target the gate can't work
  out (`ln -s "$(pwd)" s`), a write below a folder an extract wrote earlier in the command (what lands there,
  links included, can't be known), and a command whose links lead to more than 256 places or that makes more than
  64 (a link pointing inside itself, `ln -sfn l/a l`, held the hook past its timeout: security review of #856).
  Removing or renaming the link itself (`rm s`, `mv s t`) isn't judged at its target. Not covered: links made by
  an inline program (`python3 -c 'os.symlink(…)'`, `perl`, `ruby`) or zsh's `zf_ln`, and an `ln` behind a launcher
  (`env`, `timeout`, `xargs`, `find -exec`) until the launcher unwrapping in #855 lands.
