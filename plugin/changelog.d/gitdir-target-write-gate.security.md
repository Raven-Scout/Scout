- **A scheduled run can't write the git dir a `.git` file points to, or a bare repository**
  (`engine/scout/kb/hook_paths.py`). A linked worktree's `.git` is a file (`gitdir: <path>`) that names a git
  dir somewhere else: a bare repository, or `<main>/.git/worktrees/<name>`, whose `commondir` names the main
  git dir. Nothing in such a path need say `.git`, so a run could plant `bare.git/hooks/pre-commit` (with `cp`,
  `split`'s output prefix or `tar -C`) or rewrite `bare.git/HEAD` and `bare.git/config` (security review of #842,
  round 3). The git dir and common dir behind each `.git` file of the engine's checkout and of the folders in
  `~/.scout-worktrees` are protected paths now, for the run gate and for the OS write sandbox, which denies
  them whole. The run gate also refuses a write to any folder that looks like a git dir (a `HEAD` beside
  `objects` and `refs`, or beside a `commondir` file), or to anything below one, wherever it is, and an extract
  into a folder that holds one. The engine-change flow is unchanged: its clones have their own `.git` folder,
  which git itself writes in.
