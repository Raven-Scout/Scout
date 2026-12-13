- **`scoutctl action-items precommit` runs every pre-commit check on today's action items in one call** (#931,
  part 1; `engine/scout/action_items/precommit.py`, `phases/core/action-items.md`). In order: `tags` (every task
  line has a `[#TAG]`, none on two open tasks) and `checked-rows` (checked rows only in ✅ Recently Completed),
  which the phase did with two shell greps; two new checks, `layout` (the fixed sections in order and each once,
  🪵 Run notes last with at most 3 runs) and `parents` (an open parent has two or more open children, across the
  daily file and the backlog, and no `Action:`); then the existing `check-continuity`, `check-review-requests`,
  `check-tier-ceiling`, `check-demotion`, `check-titles`, `check-linear-delta` (Linear connected) and
  `check-red-polls` (Slack connected; neither on a `weekend-briefing`) and `check-size` (a warning). It prints one
  pass/fail line per check with a failing check's own findings under it, or `--json`. Exit 0 = commit, 1 = fix
  each FAIL and run it again, 2 = nothing to fix, add the 🪵 Run notes lines it prints. Each `check-*` command
  still works alone and is called in-process, so its findings are the same. `tags` reads a task's tag as the
  parser does, right after the checkbox: a `[#TAG]` later in the line is a reference, not the task's id.
- **`check-continuity` counts an item the user dropped with a `//==<<` directive** (#931). The run records it under
  its 🪵 Run notes entry as `- Dropped [#TAG] — <the directive>`, and the check counts it only when git shows the
  user's own commit (not a run's) adding a `//==<<` line to that task. The phase always said such a drop accounts
  for one, but the count could not see it, so a run with one had no way to pass; a run can't pass by writing the
  line alone.
- **The action-items phase is shorter** (#931): it says "run `precommit` and fix what it reports" in place of eight
  separate commands, two greps and their exit-code handling, and drops text it said twice. One file template now
  shows the fixed sections in order (the old one still had `## ✅ Done` and `## Carryover` headings the section list
  contradicted). 59.5 KB → 55.0 KB, and the assembled briefing/consolidation brain ~48,450 → ~47,323 tokens.
