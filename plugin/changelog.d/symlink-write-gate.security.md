- **A scheduled run can't write through a link it made earlier in the same command** (`engine/scout/kb/live_run.py`).
  The run gate judged a write by its spelling and resolved only links already on disk, so a command that first
  made a link and then copied or extracted through it wrote wherever the link pointed: `ln -s ~/code/repo /tmp/s
  && tar -xf a.tar -C /tmp/s` into a repository's root, `ln -s repo/.git/hooks h && cp x h/pre-commit` into its
  hooks (round-2 security review of #842). The links a command makes (`ln` and `gln`, symbolic or hard, `link`,
  `cp -s` and `cp -l`) are now kept, and a later write, copy, extract, split or removal whose path crosses one is
  judged at the link's target too, through chains of links and `..`, with a symlink's relative target read from
  its own folder. A link and a later path match however each is spelled: from the session's folder or absolute,
  or through a folder already on disk under another name (`/tmp` is `/private/tmp`). A command that makes a link
  is walked a second time, so a write before the link in a loop's text is judged through it too. A link whose target the gate can't work out (`ln -s "$(pwd)" s`) refuses any
  write through it.
