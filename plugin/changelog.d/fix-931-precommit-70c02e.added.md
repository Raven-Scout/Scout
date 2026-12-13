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
- **`check-continuity` counts a task as closed today only when it was open in the earlier file** (#931). It
  counted every checked row, so a ✅ row carried from an earlier day excused a collapsed item. A drop the user asks
  for, by `//==<<` directive, reply or reaction, is a closure: the run ticks it into ✅ Recently Completed with the
  directive as evidence, as the close-out rules already said.
- **The action-items phase is shorter** (#931): it says "run `precommit` and fix what it reports" in place of eight
  separate commands, two greps and their exit-code handling, and drops text it said twice. One file template now
  shows the fixed sections in order (the old one still had `## ✅ Done` and `## Carryover` headings the section list
  contradicted). 59.5 KB → 54.9 KB, and the assembled briefing/consolidation brain ~48,450 → ~47,292 tokens.
