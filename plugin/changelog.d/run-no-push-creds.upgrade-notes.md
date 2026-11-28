- **Scheduled runs no longer have your GitHub login** (2026-11-28). A run's `gh` is signed out and git has
  no credential helper: in a sandboxed run from the engine update itself (the sandbox denies gh's config
  folder), everywhere once `/scout-update` re-renders `scripts/claude-with-retry.sh`. So the
  consolidation run's GitHub scan (`phases/connectors/github.md`: `gh pr list --author @me`,
  `gh search prs --involves @me`) gets nothing back for private repositories and `@me`. That is on
  purpose until runs get a read-only way in; your own sessions, the run broker and `scoutctl delegate sync`
  keep their credentials. A run that used to push an engine branch or open a draft PR (outside the write
  sandbox) now commits locally and names the branch in its wrap.
