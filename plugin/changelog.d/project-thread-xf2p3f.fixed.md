- **Budget settings in `scout-config.yaml` always count.** With a `per_runtime` section under `budget:`, the budget
  check ignored the settings below it, and `scoutctl budget set` wrote its values there and said it had saved them. A
  budget on one line (`budget: {daily_usd: 7}`) was ignored too, and the $50 default applied. Both are read now, also
  for `heartbeat:`, `off_peak:` and `logs:`. Limits you set earlier that had no effect start to apply.
- **`scoutctl budget set` reports only what the budget check will use.** It reads its own edit back before it saves,
  and says so and writes nothing when the file is written in a way it can't edit safely. It no longer adds a second
  `budget:` key below one it didn't recognize, and it keeps limits set under the older `plan:` and `thresholds:` keys.
