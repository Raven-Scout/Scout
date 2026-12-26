- **The budget check waits for the newest usage-limit reset, not the latest one it has seen**
  (`engine/scout/scripts/budget_check.py`). It kept runs paused until the latest reset any limit message in
  the last eight days had named, so a newer message naming an earlier reset could never end the pause
  sooner, while the health report's `runs.paused` already said the earlier time. Each agent runtime's newest
  limit message that names a reset now decides that runtime's pause; one runtime's message still never ends
  another's.
