- **A failed run pauses the next ones only when Claude itself reported a limit** (`templates/scripts/rate-limit-detect.sh.tmpl`,
  `engine/scout/run_failure.py`). The check looked for words such as "429", "capacity", "throttle" or "rate limit"
  anywhere in the last 100 lines of the run's log, so a connector's error, a file size or the session's own summary
  could hold every run for two hours. The engine now answers (`scoutctl run-failure limit`): a limit counts only where
  it opens one of Claude Code's own lines, in the last attempt, outside the session's last message. Spend limits, used-up
  extra usage or credits, an API account's own limits, a paused organization and "experiencing high load" are recognised
  too. The reset, in the pause and in the run ledger, is read only from the limit's own line, and the run ledger names a
  run `rate_limited` by the same rule.
