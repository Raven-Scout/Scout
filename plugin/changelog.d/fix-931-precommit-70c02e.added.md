- **`scoutctl action-items precommit` runs every pre-commit check on today's action items in one call** (#931,
  part 1; `engine/scout/action_items/precommit.py`, `phases/core/action-items.md`). In order: `tags` (every task
  line has a `[#TAG]`, none on two open tasks) and `checked-rows` (checked rows only in ✅ Recently Completed),
  which the phase did with two shell greps, then the existing `check-continuity`, `check-review-requests`,
  `check-tier-ceiling`, `check-demotion`, `check-titles`, `check-linear-delta` (Linear connected) and
  `check-red-polls` (Slack connected; neither on a `weekend-briefing`) and `check-size` (a warning). It prints one
  pass/fail line per check with a failing check's own findings under it, or `--json`. Exit 0 = commit, 1 = fix
  each FAIL and run it again, 2 = nothing to fix, add the 🪵 Run notes lines it prints. Each `check-*` command
  still works alone and is called in-process, so its findings are the same. The action-items phase now says
  "run it and fix what it reports" in place of eight separate commands, two greps and their exit-code handling:
  59.5 KB → 58.1 KB, and the assembled briefing/consolidation brain ~48,450 → ~48,067 tokens.
