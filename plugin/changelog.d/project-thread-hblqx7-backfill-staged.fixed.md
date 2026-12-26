- **The step after a run no longer commits work a dead run left staged**
  (`templates/scripts/post-session-backfill.sh.tmpl`). It adds missing task ids and commits them. A run killed
  between `git add` and `git commit` leaves its files staged, half-written ones included, and that commit took them
  all in under "backfill stable prefixes". It now commits only the files it changed itself that were clean before,
  and names the rest in the run log.
