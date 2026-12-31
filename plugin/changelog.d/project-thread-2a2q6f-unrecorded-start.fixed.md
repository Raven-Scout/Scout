- **No scheduled run starts while its start can't be recorded.** When `.scout-logs/usage-tracker.jsonl` couldn't be
  written (it belonged to root after a `sudo`, or was restored read-only), the scheduler started the same slot again on
  each tick, the heartbeat launched another run every 30 minutes, and the budget check saw none of the cost. Now
  neither starts a run, and Health says which file to look at.
