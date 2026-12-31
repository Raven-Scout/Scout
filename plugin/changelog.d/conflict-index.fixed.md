- **A run no longer breaks `git merge --abort` in a notes folder with an unfinished merge.** When a run tried to save
  a file that was still in conflict, git refused, and Scout put the file's git entries back wrongly. After that,
  `git merge --abort` and `git fsck` failed.
