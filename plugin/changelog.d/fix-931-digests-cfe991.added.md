- **The session context precomputes what the action-items phase used to read and count** (#931, part 2;
  `engine/scout/action_items/audit_digest.py`, `surface_rules.py`, `day_counts.py`, `scripts/pre_session_data.py`).
  `scoutctl pre-session data` now writes three small digests into `.scout-cache/session-context.json`, for today
  in the vault's timezone: `open_audit_patterns`, the mistake audit's Open patterns (number, title, the fix it
  names, `since` and `days_open`, longest-stuck first, at most 25), so the *Critical Blocks Check* no longer reads
  the whole audit (hundreds of KB in a mature vault); `surface_triggers`, each open task entity's `surface_rule`
  applied to today (`live` with its priority and label, `muted`, or `judge` when a condition is the run's to decide,
  on a `surface_daily` task too); and `day_counts`, the open rows in the newest daily file and the backlog and the day-planning
  line's counts. Which pattern is a blocker and how to frame a task stay the run's judgment.
- **`scoutctl action-items materialize` archives old daily files** (#931, the phase's Step 0). On every call,
  daily files dated more than 7 days before today (never a later `--date`) move into `action-items/archive/`. A
  name the archive already holds is left where it is, never overwritten, unless it is the same file: then a move
  cut short is finished. Running it again moves nothing more. The run commits the moves.
