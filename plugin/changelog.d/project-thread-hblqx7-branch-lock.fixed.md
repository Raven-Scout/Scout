- **A commit cut off by a crash no longer blocks every later one** (`templates/scripts/git-safe-commit.sh.tmpl`). A
  commit holds three git locks. The helper cleared two of them once they were provably stale, but not the branch's own
  (`.git/refs/heads/<branch>.lock`), so after a power loss at the wrong moment every run's commit failed until
  someone deleted that file by hand. It is now cleared under the same rule: old enough, and no git process running. A run that
  fails on that lock is now named a git lock failure too.
