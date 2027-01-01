- **`scoutctl action-items precommit` catches more of what a briefing can lose.** Three new checks: `closures` (a
  task closed today has its evidence, and one an agent checked says so), `carried-lines` (plan markers, `Topic:` and
  `Parent:` stay as they were before the run) and `dismissed` (an Inbox or Loose ends entry the user closed isn't
  back). `layout` also names a section without its emoji and a carry-forward banner left at the top, and `titles` an
  emoji, a dash separator or a reference in a new title. Each prints how to pass, and `carried-lines` accepts a
  `- Carry change [#TAG] — <reason>` line in 🪵 Run notes. The session context has a new field, `task_lines_before`.
