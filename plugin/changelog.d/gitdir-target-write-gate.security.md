- **A scheduled run can't write the git dir a `.git` file points to, or a bare repository**
  (`engine/scout/kb/hook_paths.py`). A linked worktree's `.git` is a file (`gitdir: <path>`) that names a git
  dir somewhere else: a bare repository, or `<main>/.git/worktrees/<name>`, whose `commondir` names the main
  git dir. Nothing in such a path need say `.git`, so a run could plant `bare.git/hooks/pre-commit` (with `cp`,
  `split`'s output prefix or `tar -C`) or rewrite `bare.git/HEAD` and `bare.git/config` (security review of #842,
  round 3). The git dir and common dir behind each `.git` file of the engine's checkout and of the folders in
  `~/.scout-worktrees` are protected paths now, for the run gate and for the OS write sandbox, which denies
  them whole; a `.git` file counts only when it names a folder shaped like a git dir, and never the vault, a
  home or a folder holding either. So a `git fetch`, `pull` or commit during a run fails in any repository a
  folder in `~/.scout-worktrees` is a linked worktree of (`status`, `diff` and `log` still work). The run gate
  also refuses a write to any folder that looks like a git dir (a `HEAD` beside `objects` and `refs`, or beside
  a `commondir` file), or to anything below one, wherever it is; an extract into a folder that holds one; and
  moving or removing a folder that holds one up to three levels down, which could make it again with a hook
  planted (a whole checkout, whose git dir is its `.git`, may still be removed). That look is capped per call
  at 50,000 entries read and 2 seconds, past which the removal is refused as a folder too big to look through
  (name a narrower one), so a folder of a few thousand notes may still be moved. That goes for `mv`, `rm`,
  macOS `trash` and for what an inline program that renames or removes anything takes as a literal (Python's
  `os.rename`/`shutil.rmtree`, Node's `renameSync`/`rmSync`, Ruby's `File.rename`/`FileUtils`, Perl's
  `rename`). Its other strings that could be a path, and each word passed to it, are refused only when they are
  or are in a git dir, or hold one a `.git` file names, so a program that removes a file it builds from `/tmp`
  still runs. The engine-change flow is unchanged: its clones have their own `.git` folder, which git itself
  writes in.
