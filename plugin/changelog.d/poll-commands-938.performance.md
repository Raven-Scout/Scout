- **`scoutctl changes snapshot --json` works out only new commits** (`engine/scout/changes/commit_cache.py`,
  `snapshot.py`, #938). What the changes map reads from each commit alone (its row, the governance markers it hits,
  whether it adds an inline comment, what it changed) is kept between reads, keyed by commit sha, in a file per vault
  in the owner store, never in `.scout-cache/`: a run can't write it, so it can't record "this commit hit nothing"
  for its own commit. A file written by other engine code is ignored and rebuilt, nothing worked out while a git
  call failed is kept, a rollback's verdict (which depends on HEAD) is kept only for the HEAD it was worked out on,
  and the diffs it reads ignore any textconv, external diff or `-diff` (binary) attribute the vault's
  `.gitattributes` sets. The file is capped by entries and bytes, dropping what reads stopped using first. The
  governance check reads what each commit changed in one `git diff-tree --stdin`, the inline comments are listed once for both reports, and the run-commit ledger is read once per read. The document
  is byte for byte what it was. On a 365-day stand-in vault (2,248 commits) a read went from 81-86 s and about
  1,000 git processes to 8.6 s on the first read and 2-3.5 s (46 git processes) after it.
